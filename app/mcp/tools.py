"""把 MCP 工具适配成 agent 的 ``Tool``。

三件事：
1. **命名**：模型看到的工具名是 ``mcp__<server>__<tool>``。前缀既避免与内置
   工具撞名，也让审批卡与事件流能一眼看出调用来自外部 server。OpenAI 对工具名
   有 ``^[a-zA-Z0-9_-]{1,64}$`` 的硬限制，所以这里做清洗与截断。
2. **schema**：直接复用 server 给的 inputSchema（已由 client 收敛成 object schema）。
3. **审批**：默认每个调用都要确认。MCP server 不受工作区路径沙箱约束，
   审批是唯一闸门；信任某个 server 时可以在设置里给它开自动放行。

Plan 模式一律不注入 MCP 工具：协议里的 readOnlyHint 只是「提示」，
规范明确要求客户端不得据此做安全决策。
"""

from __future__ import annotations

import re
from typing import Any, Iterable

from app.agent.tools import DANGER_WRITE, Tool
from app.i18n import tr

from .client import ERROR_PREFIX, McpClientManager, McpToolInfo

MCP_TOOL_PREFIX = "mcp__"
MAX_TOOL_NAME = 64
# description 过长会挤占上下文，MCP 工具的说明保留到这个长度即可
MAX_DESCRIPTION_CHARS = 1200

_INVALID_CHARS = re.compile(r"[^A-Za-z0-9_-]")


def sanitize_segment(value: str) -> str:
    """把任意名字清洗成合法工具名片段。"""
    cleaned = _INVALID_CHARS.sub("_", value.strip())
    return cleaned or "server"


def _fit(server: str, tool: str) -> str:
    """拼出不超过 64 字符的名字；超长时工具名优先，server 名让步。"""
    name = f"{MCP_TOOL_PREFIX}{server}__{tool}"
    if len(name) <= MAX_TOOL_NAME:
        return name
    room = MAX_TOOL_NAME - len(MCP_TOOL_PREFIX) - 2  # 2 是中间的 "__"
    tool_part = tool[: max(1, room * 3 // 5)]
    server_part = server[: max(1, room - len(tool_part))]
    return f"{MCP_TOOL_PREFIX}{server_part}__{tool_part}"


def tool_name_for(info: McpToolInfo, taken: Iterable[str] = ()) -> str:
    """生成唯一工具名。冲突时追加 ``_2``、``_3``…（保持总长不超限）。"""
    used = set(taken)
    server = sanitize_segment(info.server_name)
    tool = sanitize_segment(info.name)
    candidate = _fit(server, tool)
    suffix = 2
    while candidate in used:
        marker = f"_{suffix}"
        candidate = _fit(server, tool)[: MAX_TOOL_NAME - len(marker)] + marker
        suffix += 1
    return candidate


def _description(info: McpToolInfo) -> str:
    text = info.description or tr("mcp.tools._description.1", info.name, info.server_name)
    text = f"[MCP:{info.server_name}] {text}"
    if len(text) > MAX_DESCRIPTION_CHARS:
        text = text[:MAX_DESCRIPTION_CHARS].rstrip() + "…"
    return text


def build_mcp_tools(
    manager: McpClientManager,
    *,
    reserved: Iterable[str] = (),
    plan_mode: bool = False,
) -> list[Tool]:
    """把已连接 server 的工具转成 ``Tool`` 列表。

    ``reserved`` 是内置工具名，用来避开冲突；``plan_mode`` 为真时返回空列表。
    """
    if plan_mode:
        return []

    auto_approve: dict[str, bool] = {
        status.config.id: status.config.auto_approve for status in manager.statuses
    }

    tools: list[Tool] = []
    taken = list(reserved)
    for info in manager.tools:
        name = tool_name_for(info, taken)
        taken.append(name)
        tools.append(
            Tool(
                name=name,
                description=_description(info),
                parameters=info.parameters,
                func=_make_runner(manager, info),
                # 未知能力的外部工具默认要审批；信任的 server 可以关掉
                requires_approval=not auto_approve.get(info.server_id, False),
                # 标成写类：让 runtime 拍快照、界面刷新文件树。
                # MCP 工具可能改文件也可能只读，宁可按「可能改」处理。
                danger=DANGER_WRITE,
            )
        )
    return tools


def _make_runner(manager: McpClientManager, info: McpToolInfo):
    """闭包里固定 server 与真实工具名，模型传的参数原样透传。"""

    def run(args: dict[str, Any]) -> str:
        text, is_error = manager.call_tool(info.server_id, info.name, args)
        if is_error and not text.startswith(ERROR_PREFIX):
            return f"{ERROR_PREFIX}{text}"
        return text

    return run
