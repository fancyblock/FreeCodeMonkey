"""MCP 客户端：连接生命周期与同步调用。

对外只有同步方法，内部全部投递到 ``AsyncBridge`` 的常驻协程执行。
依赖缺失、命令写错、端点不可达都不会抛到界面：连接失败记在状态里，
该 server 的工具不进入工具列表，其余 server 照常工作。

支持 stdio（本机子进程）与 Streamable HTTP（已运行的端点）两种传输。
http 分支只面向内网或自建的无鉴权 server：不附带自定义请求头，
需要 Bearer token 或 OAuth 的服务暂不支持。
"""

from __future__ import annotations

import contextlib
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any

from .bridge import AsyncBridge, BridgeTimeout
from .config import DEFAULT_TIMEOUT_SECONDS, McpServerConfig

from app.i18n import tr

# 连接阶段的额外余量：冷启动一个 npx / uvx server 可能要好几秒，
# 远端握手与 TLS 协商也可能慢
CONNECT_TIMEOUT_MARGIN = 60
# 调用阶段的额外余量：SDK 自己也有 read_timeout，这里只是兜底
CALL_TIMEOUT_MARGIN = 10

# 禁用的 server 写进 status.error 的固定文案：界面靠它区分「未启用」与「连接失败」
DISABLED_ERROR = tr("mcp.disabled_error")

ERROR_PREFIX = tr("mcp.client.1")
# 自建 server 的默认端点路径，配错时最常见的原因就是漏了它
HTTP_PATH_HINT = tr("mcp.client.2")


def _http_failure_hint(text: str) -> str:
    """把常见的 HTTP 失败翻译成可操作的提示。"""
    lowered = text.lower()
    if "not found" in lowered:
        return tr("mcp.client._http_failure_hint.1")
    if "unauthorized" in lowered:
        return tr("mcp.client._http_failure_hint.2")
    if "forbidden" in lowered:
        return tr("mcp.client._http_failure_hint.3")
    return HTTP_PATH_HINT


def available() -> bool:
    """mcp 依赖是否可用。缺失时应用照常启动，只是没有 MCP 工具。"""
    try:
        import mcp.client  # noqa: F401
    except Exception:  # noqa: BLE001 - 缺依赖或版本不兼容都按不可用处理
        return False
    return True


def _root_exception(exc: BaseException) -> BaseException:
    """展开 ExceptionGroup，取出真正的原因。

    SDK 的传输跑在 anyio task group 里，连接失败会被包成 ExceptionGroup，
    直接 str() 只剩一句 "unhandled errors in a TaskGroup"，对定位毫无帮助。
    """
    for _ in range(10):
        inner = getattr(exc, "exceptions", None)
        if not inner:
            return exc
        exc = inner[0]
    return exc


def _brief(exc: BaseException, limit: int = 300) -> str:
    root = _root_exception(exc)
    text = f"{type(root).__name__}: {root}".strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def _target_for(config: McpServerConfig) -> Any:
    """把配置翻译成 ``Client`` 能接受的连接目标。

    Client 拿到 URL 字符串时自动走 streamable_http_client，拿到
    ``StdioServerParameters`` 时拉起子进程。两条路建出来的 Client 行为一致，
    因此上层的 list_tools / call_tool 不需要区分传输方式。
    """
    if config.is_http:
        return config.url.strip()

    from mcp.client.stdio import StdioServerParameters

    return StdioServerParameters(
        command=config.command,
        args=list(config.args),
        env=dict(config.env) or None,
        cwd=config.cwd or None,
    )


def _clean_schema(raw: Any) -> dict[str, Any]:
    """把 server 给的 inputSchema 收敛成模型能接受的 object schema。

    某些 server 会给出空 schema 或省略 type，直接交给 bind_tools 会被
    provider 拒绝，所以这里统一补齐。
    """
    if not isinstance(raw, dict):
        return {"type": "object", "properties": {}}
    schema = dict(raw)
    schema.setdefault("type", "object")
    if schema.get("type") != "object":
        return {"type": "object", "properties": {}}
    if not isinstance(schema.get("properties"), dict):
        schema["properties"] = {}
    return schema


@dataclass
class McpToolInfo:
    """一个可暴露给模型的 MCP 工具（尚未做命名转换）。"""

    server_id: str
    server_name: str
    name: str
    description: str = ""
    parameters: dict[str, Any] = field(default_factory=dict)
    read_only: bool = False


@dataclass
class McpServerStatus:
    """一次连接尝试的结果，供设置页与状态栏展示。"""

    config: McpServerConfig
    connected: bool = False
    error: str = ""
    tools: list[McpToolInfo] = field(default_factory=list)


class McpClientManager:
    """管理所有 MCP server 的连接与工具清单。

    生命周期：``connect_all()`` 建立连接并缓存工具 → 任务期间
    ``call_tool()`` → 退出时 ``close_all()``。重复 connect_all 会先关旧连接。
    """

    def __init__(self, bridge: AsyncBridge | None = None) -> None:
        self._bridge = bridge or AsyncBridge()
        self._owns_bridge = bridge is None
        self._stacks: dict[str, AsyncExitStack] = {}
        self._clients: dict[str, Any] = {}
        self._statuses: dict[str, McpServerStatus] = {}
        self._tools: list[McpToolInfo] = []
        # 调用超时或连接被 server 端掐断后，不再继续往里投任务
        self._broken: set[str] = set()

    # ---- 查询 ----
    @property
    def statuses(self) -> list[McpServerStatus]:
        return list(self._statuses.values())

    @property
    def tools(self) -> list[McpToolInfo]:
        """已连接 server 暴露的全部工具；未连接时为空。"""
        return list(self._tools)

    @property
    def connected_count(self) -> int:
        return sum(1 for status in self._statuses.values() if status.connected)

    def status(self, server_id: str) -> McpServerStatus | None:
        return self._statuses.get(server_id)

    # ---- 连接 ----
    def connect_all(self, configs: list[McpServerConfig]) -> list[McpServerStatus]:
        """按配置依次连接；单个失败不影响其它 server。"""
        self.close_all()

        if not available():
            self._statuses = {
                config.id: McpServerStatus(
                    config=config, error=tr("mcp.client.McpClientManager.connect_all.1")
                )
                for config in configs
            }
            return list(self._statuses.values())

        try:
            self._bridge.start()
        except Exception as exc:  # noqa: BLE001 - 起不了线程就全部标失败
            self._statuses = {
                config.id: McpServerStatus(config=config, error=_brief(exc))
                for config in configs
            }
            return list(self._statuses.values())

        statuses: list[McpServerStatus] = []
        tools: list[McpToolInfo] = []
        for config in configs:
            status = McpServerStatus(config=config)
            if not config.enabled:
                status.error = DISABLED_ERROR
                statuses.append(status)
                continue
            try:
                config.validate()
                infos = self._bridge.submit(
                    lambda item=config: self._connect(item),
                    timeout=config.call_timeout + CONNECT_TIMEOUT_MARGIN,
                )
            except Exception as exc:  # noqa: BLE001 - 连接失败要能继续下一个
                status.error = _brief(exc)
                if config.is_http:
                    status.error += _http_failure_hint(status.error)
            else:
                status.connected = True
                status.tools = infos
                tools.extend(infos)
            statuses.append(status)

        self._statuses = {status.config.id: status for status in statuses}
        self._tools = tools
        return statuses

    async def _connect(self, config: McpServerConfig) -> list[McpToolInfo]:
        """在 supervisor 协程里建立一条连接。

        AsyncExitStack 必须留到关闭时再退出，因此它的 enter 与 exit 都发生在
        同一个 supervisor task 内——这是 anyio 的硬性要求。
        """
        from mcp.client import Client

        stack = AsyncExitStack()
        try:
            client = await stack.enter_async_context(
                Client(
                    _target_for(config),
                    read_timeout_seconds=float(config.call_timeout),
                )
            )
            result = await client.list_tools()
        except BaseException:
            with contextlib.suppress(Exception):
                await stack.aclose()
            raise

        self._stacks[config.id] = stack
        self._clients[config.id] = client
        self._broken.discard(config.id)

        infos: list[McpToolInfo] = []
        for tool in result.tools:
            annotations = getattr(tool, "annotations", None)
            infos.append(
                McpToolInfo(
                    server_id=config.id,
                    server_name=config.name,
                    name=str(tool.name),
                    description=(tool.description or "").strip(),
                    parameters=_clean_schema(getattr(tool, "input_schema", None)),
                    read_only=bool(getattr(annotations, "read_only_hint", False)),
                )
            )
        return infos

    # ---- 调用 ----
    def call_tool(
        self,
        server_id: str,
        name: str,
        args: dict[str, Any],
    ) -> tuple[str, bool]:
        """调用一个 MCP 工具，返回 ``(文本结果, 是否出错)``。

        任何失败都转成文本，不向调用方抛异常——与 ``Workspace.call`` 的约定一致。
        """
        if not available():
            return tr("mcp.client.McpClientManager.call_tool.1", ERROR_PREFIX), True
        if server_id in self._broken:
            return (
                tr("mcp.client.McpClientManager.call_tool.2", ERROR_PREFIX, self._server_label(server_id)),
                True,
            )
        if server_id not in self._clients:
            return tr("mcp.client.McpClientManager.call_tool.3", ERROR_PREFIX, self._server_label(server_id)), True

        timeout = self._timeout_for(server_id)
        try:
            return self._bridge.submit(
                lambda: self._call(server_id, name, args),
                timeout=timeout + CALL_TIMEOUT_MARGIN,
            )
        except BridgeTimeout:
            self._broken.add(server_id)
            return (
                tr("mcp.client.McpClientManager.call_tool.4", ERROR_PREFIX, name, timeout),
                True,
            )
        except Exception as exc:  # noqa: BLE001 - 协议错误、进程退出都归为一类
            self._broken.add(server_id)
            return tr("mcp.client.McpClientManager.call_tool.5", ERROR_PREFIX, _brief(exc)), True

    async def _call(
        self,
        server_id: str,
        name: str,
        args: dict[str, Any],
    ) -> tuple[str, bool]:
        client = self._clients.get(server_id)
        if client is None:
            raise RuntimeError(tr("mcp.client.McpClientManager._call.1"))
        result = await client.call_tool(name, args or {})
        return _render_result(result)

    def _timeout_for(self, server_id: str) -> int:
        status = self._statuses.get(server_id)
        return status.config.call_timeout if status else DEFAULT_TIMEOUT_SECONDS

    def _server_label(self, server_id: str) -> str:
        status = self._statuses.get(server_id)
        return status.config.label if status else server_id

    # ---- 关闭 ----
    def close_all(self) -> None:
        """关闭全部连接并回收循环线程。重复调用安全。"""
        if self._stacks:
            try:
                # 关闭连接通常不到一秒；给 10 秒是防某个 server 卡在收尾上
                self._bridge.submit(self._close_stacks, timeout=10)
            except Exception:  # noqa: BLE001 - 关闭失败也只能继续收尾
                pass
        self._stacks.clear()
        self._clients.clear()
        self._tools = []
        self._broken.clear()
        self._statuses.clear()
        if self._owns_bridge:
            self._bridge.shutdown()

    async def _close_stacks(self) -> None:
        """逆序关闭：后连上的先断，避免 server 之间互相依赖时提前失效。"""
        for server_id in reversed(list(self._stacks)):
            stack = self._stacks.pop(server_id, None)
            self._clients.pop(server_id, None)
            if stack is None:
                continue
            with contextlib.suppress(Exception):
                await stack.aclose()


def _render_result(result: Any) -> tuple[str, bool]:
    """把 CallToolResult 压成纯文本。

    图片与音频只给占位说明：本项目的对话链路没有多模态输入通道，
    把 base64 塞进上下文只会白白烧 token。
    """
    parts: list[str] = []
    for block in getattr(result, "content", None) or []:
        kind = str(getattr(block, "type", ""))
        if kind == "text":
            parts.append(str(getattr(block, "text", "")))
        elif kind == "image":
            mime = str(getattr(block, "mime_type", "image"))
            size = len(str(getattr(block, "data", "") or ""))
            parts.append(tr("mcp.client._render_result.1", mime, size))
        elif kind == "audio":
            mime = str(getattr(block, "mime_type", "audio"))
            size = len(str(getattr(block, "data", "") or ""))
            parts.append(tr("mcp.client._render_result.2", mime, size))
        elif kind == "resource":
            resource = getattr(block, "resource", None)
            text = getattr(resource, "text", None)
            uri = getattr(resource, "uri", "")
            parts.append(str(text) if text else tr("mcp.client._render_result.3", uri))
        else:
            parts.append(str(block))

    text = "\n".join(part for part in parts if part).strip()
    if not text:
        text = tr("mcp.client._render_result.4")
    return text, bool(getattr(result, "is_error", False))
