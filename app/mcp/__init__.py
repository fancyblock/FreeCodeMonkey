"""MCP（Model Context Protocol）客户端支持。

与界面无关：只依赖 mcp SDK，可脱离 GUI 单独测试。
依赖缺失时 ``available()`` 返回 False，应用照常启动，只是没有 MCP 工具。
"""

from .bridge import AsyncBridge, BridgeError, BridgeTimeout
from .client import DISABLED_ERROR, McpClientManager, McpServerStatus, McpToolInfo, available
from .config import (
    DEFAULT_TIMEOUT_SECONDS,
    TRANSPORT_HTTP,
    TRANSPORT_STDIO,
    TRANSPORTS,
    McpServerConfig,
    McpServerStore,
    format_args,
    format_env,
    parse_args,
    parse_env,
)

__all__ = [
    "AsyncBridge",
    "BridgeError",
    "BridgeTimeout",
    "DEFAULT_TIMEOUT_SECONDS",
    "DISABLED_ERROR",
    "McpClientManager",
    "McpServerConfig",
    "McpServerStatus",
    "McpServerStore",
    "McpToolInfo",
    "TRANSPORT_HTTP",
    "TRANSPORT_STDIO",
    "TRANSPORTS",
    "available",
    "format_args",
    "format_env",
    "parse_args",
    "parse_env",
]
