"""测试用的最小 MCP Streamable HTTP server。

由 ``tests/test_mcp_http.py`` 以子进程方式拉起，监听 127.0.0.1 的指定端口，
端点路径默认 ``/mcp``。工具与 stdio fixture 保持一致，便于对照两种传输。

单独运行（手动排查用）：
    .venv\\Scripts\\python.exe tests\\fixtures\\echo_mcp_http_server.py --port 8765
"""

from __future__ import annotations

import argparse

from mcp.server.mcpserver import MCPServer

server = MCPServer("echo-http-fixture")


@server.tool()
def add(a: int, b: int) -> int:
    """两数相加。"""
    return a + b


@server.tool()
def echo(text: str) -> str:
    """原样返回传入的文本。"""
    return text


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--path", default="/mcp")
    args = parser.parse_args()

    import anyio

    anyio.run(
        lambda: server.run_streamable_http_async(
            host="127.0.0.1",
            port=args.port,
            streamable_http_path=args.path,
        )
    )


if __name__ == "__main__":
    main()
