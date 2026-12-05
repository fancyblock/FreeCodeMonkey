"""测试用的最小 MCP stdio server。

由 ``tests/test_mcp_client.py`` 以子进程方式拉起，不参与应用运行。
只提供三个工具：add / echo / fail，覆盖正常返回、文本返回与 isError 三条路径。

单独运行（手动排查用）：.venv\\Scripts\\python.exe tests\\fixtures\\echo_mcp_server.py
"""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

server = MCPServer("echo-fixture")


@server.tool()
def add(a: int, b: int) -> int:
    """两数相加。"""
    return a + b


@server.tool()
def echo(text: str) -> str:
    """原样返回传入的文本。"""
    return text


@server.tool()
def fail() -> str:
    """故意抛错，用来验证 isError 的传递。"""
    raise ValueError("boom")


def main() -> None:
    import anyio

    anyio.run(server.run_stdio_async)


if __name__ == "__main__":
    main()
