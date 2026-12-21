"""MCP server 配置：一条连接的可持久化表示。

与 ``core/provider_config.py`` 保持同一套写法：dataclass 承载数据，
Store 负责 JSON 编解码，界面只读写属性。

支持两种传输：

- ``stdio``：由客户端拉起本机子进程，靠 stdin/stdout 通信，需要 command + args
- ``http``：连一个已在运行的 Streamable HTTP 端点，只需要 url

http 分支只面向内网或自建的**无鉴权** server：不携带自定义请求头，
也不处理 OAuth 授权流程。需要 Bearer token 的托管服务暂不支持。
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field

from app.i18n import tr

DEFAULT_TIMEOUT_SECONDS = 120
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 3600

TRANSPORT_STDIO = "stdio"
TRANSPORT_HTTP = "http"
TRANSPORTS = (TRANSPORT_STDIO, TRANSPORT_HTTP)

# 只认 http/https，避免把 localhost:8000 这种缺协议头的写法当合法地址
_URL_PATTERN = re.compile(r"^https?://\S+$", re.IGNORECASE)


def _as_int(value: object, default: int) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _as_str_list(value: object) -> list[str]:
    """兼容三种来源：JSON 数组、单个字符串、其它脏数据。"""
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def _as_str_dict(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {
        str(key).strip(): str(item)
        for key, item in value.items()
        if str(key).strip()
    }


@dataclass
class McpServerConfig:
    """一条已保存的 MCP server 配置。

    id           稳定唯一标识，工具命名与调用都靠它定位连接
    name         展示名，同时参与工具名前缀（会被清洗成合法标识符）
    transport    传输方式：stdio 或 http
    command      启动 server 的可执行文件，例如 npx / uvx / python（仅 stdio）
    args         传给 command 的参数，每项独立成行（仅 stdio）
    env          额外环境变量，与当前进程环境合并（仅 stdio）
    cwd          子进程工作目录；留空表示继承应用进程的当前目录（仅 stdio）
    url          Streamable HTTP 端点地址，例如 http://127.0.0.1:8000/mcp（仅 http）
    enabled      关掉后不连接，也不暴露任何工具
    auto_approve 该 server 的工具免审批；默认关闭，因为它绕过了工作区路径沙箱
    timeout      单次调用的超时秒数
    """

    id: str
    name: str
    command: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    cwd: str = ""
    url: str = ""
    enabled: bool = True
    auto_approve: bool = False
    timeout: int = DEFAULT_TIMEOUT_SECONDS
    transport: str = TRANSPORT_STDIO

    @classmethod
    def create(
        cls,
        name: str,
        command: str = "",
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
        cwd: str = "",
        url: str = "",
        transport: str = TRANSPORT_STDIO,
        enabled: bool = True,
        auto_approve: bool = False,
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
    ) -> "McpServerConfig":
        return cls(
            id=uuid.uuid4().hex,
            name=name,
            command=command,
            args=list(args or []),
            env=dict(env or {}),
            cwd=cwd,
            url=url,
            enabled=enabled,
            auto_approve=auto_approve,
            timeout=timeout,
            transport=transport if transport in TRANSPORTS else TRANSPORT_STDIO,
        )

    @property
    def label(self) -> str:
        for value in (self.name, self.command, self.url):
            if value.strip():
                return value.strip()
        return tr("mcp.config.McpServerConfig.label.1")

    @property
    def is_http(self) -> bool:
        return self.transport == TRANSPORT_HTTP

    @property
    def call_timeout(self) -> int:
        """夹到合理区间的超时秒数。"""
        return max(MIN_TIMEOUT_SECONDS, min(self.timeout, MAX_TIMEOUT_SECONDS))

    def validate(self) -> None:
        """保存前的校验。只检查结构性问题，不验证端点是否真的可达。"""
        if not self.name.strip():
            raise ValueError(tr("mcp.config.McpServerConfig.validate.1"))
        if self.is_http:
            target = self.url.strip()
            if not target:
                raise ValueError(tr("mcp.config.McpServerConfig.validate.2", self.label))
            if not _URL_PATTERN.match(target):
                raise ValueError(
                    tr("mcp.config.McpServerConfig.validate.3", self.label)
                )
            return
        if not self.command.strip():
            raise ValueError(tr("mcp.config.McpServerConfig.validate.4", self.label))

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "transport": self.transport,
            "command": self.command,
            "args": list(self.args),
            "env": dict(self.env),
            "cwd": self.cwd,
            "url": self.url,
            "enabled": self.enabled,
            "auto_approve": self.auto_approve,
            "timeout": self.timeout,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> "McpServerConfig":
        # 旧配置没有 transport 字段，一律按 stdio 处理；非法取值同样归一
        transport = str(data.get("transport") or TRANSPORT_STDIO)
        if transport not in TRANSPORTS:
            transport = TRANSPORT_STDIO
        return cls(
            id=str(data.get("id") or uuid.uuid4().hex),
            name=str(data.get("name", "")),
            command=str(data.get("command", "")),
            args=_as_str_list(data.get("args", [])),
            env=_as_str_dict(data.get("env", {})),
            cwd=str(data.get("cwd", "")),
            url=str(data.get("url", "")),
            enabled=bool(data.get("enabled", True)),
            auto_approve=bool(data.get("auto_approve", False)),
            timeout=_as_int(data.get("timeout", DEFAULT_TIMEOUT_SECONDS), DEFAULT_TIMEOUT_SECONDS),
            transport=transport,
        )


class McpServerStore:
    """配置列表的 JSON 编解码。脏数据一律跳过，不让一条坏配置拖垮整张表。"""

    @staticmethod
    def loads(raw: str) -> list[McpServerConfig]:
        if not raw:
            return []
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        result: list[McpServerConfig] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            try:
                config = McpServerConfig.from_dict(item)
                config.validate()
            except ValueError:
                continue
            result.append(config)
        return result

    @staticmethod
    def dumps(configs: list[McpServerConfig]) -> str:
        return json.dumps([config.to_dict() for config in configs], ensure_ascii=False)


def parse_args(text: str) -> list[str]:
    """把「每行一个参数」的文本解析成列表。

    不用 shlex：Windows 路径里的反斜杠会被当成转义符吃掉，
    而 MCP 的 args 本来就是数组，按行输入最不容易出错。
    """
    return [line.strip() for line in text.splitlines() if line.strip()]


def format_args(args: list[str]) -> str:
    return "\n".join(args)


def parse_env(text: str) -> dict[str, str]:
    """把 ``KEY=VALUE`` 多行文本解析成字典；空行与 # 注释忽略。"""
    env: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, separator, value = stripped.partition("=")
        key = key.strip()
        if not key or not separator:
            continue
        env[key] = value.strip()
    return env


def format_env(env: dict[str, str]) -> str:
    return "\n".join(f"{key}={value}" for key, value in env.items())
