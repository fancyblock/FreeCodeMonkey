"""验证 Streamable HTTP 传输：配置模型 + 真实本地端点。

fixture 用 uvicorn 起在 127.0.0.1 的随机空闲端口，端点路径 /mcp。
不依赖外网，也不需要任何鉴权信息。
运行：.venv\\Scripts\\python.exe tests\\test_mcp_http.py
"""

from __future__ import annotations

import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.mcp import (
    TRANSPORT_HTTP,
    TRANSPORT_STDIO,
    McpClientManager,
    McpServerConfig,
    McpServerStore,
    available,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
HTTP_SERVER = FIXTURES / "echo_mcp_http_server.py"
STDIO_SERVER = FIXTURES / "echo_mcp_server.py"
STARTUP_TIMEOUT = 40.0


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_port(port: int, timeout: float = STARTUP_TIMEOUT) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.2)
    return False


class HttpConfigTests(unittest.TestCase):
    """http 配置的编解码与校验，不涉及网络。"""

    def test_roundtrip(self) -> None:
        config = McpServerConfig.create(
            "内网",
            url="http://127.0.0.1:8000/mcp",
            transport=TRANSPORT_HTTP,
            timeout=30,
        )
        restored = McpServerStore.loads(McpServerStore.dumps([config]))[0]
        self.assertEqual(restored.transport, TRANSPORT_HTTP)
        self.assertTrue(restored.is_http)
        self.assertEqual(restored.url, "http://127.0.0.1:8000/mcp")
        self.assertEqual(restored.timeout, 30)

    def test_requires_url(self) -> None:
        config = McpServerConfig.create("x", transport=TRANSPORT_HTTP)
        with self.assertRaises(ValueError) as ctx:
            config.validate()
        self.assertIn("地址", str(ctx.exception))

    def test_rejects_missing_scheme(self) -> None:
        config = McpServerConfig.create(
            "x", url="127.0.0.1:8000/mcp", transport=TRANSPORT_HTTP
        )
        with self.assertRaises(ValueError) as ctx:
            config.validate()
        self.assertIn("http://", str(ctx.exception))

    def test_http_does_not_require_command(self) -> None:
        # http 分支下 command 留空是合法的
        config = McpServerConfig.create(
            "x", url="http://127.0.0.1:8000/mcp", transport=TRANSPORT_HTTP
        )
        config.validate()

    def test_stdio_still_requires_command(self) -> None:
        with self.assertRaises(ValueError):
            McpServerConfig.create("x").validate()

    def test_legacy_config_defaults_to_stdio(self) -> None:
        # 旧版本存下的 JSON 没有 transport 字段
        loaded = McpServerStore.loads('[{"name":"old","command":"npx"}]')
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0].transport, TRANSPORT_STDIO)
        self.assertFalse(loaded[0].is_http)

    def test_unknown_transport_falls_back(self) -> None:
        loaded = McpServerStore.loads(
            '[{"name":"x","command":"npx","transport":"sse"}]'
        )
        self.assertEqual(loaded[0].transport, TRANSPORT_STDIO)

    def test_invalid_http_entry_is_dropped_on_load(self) -> None:
        # 缺 url 的 http 配置不该混进列表
        loaded = McpServerStore.loads(
            '[{"name":"x","transport":"http","url":""}]'
        )
        self.assertEqual(loaded, [])

    def test_label_falls_back_to_url(self) -> None:
        config = McpServerConfig.create(
            "", url="http://127.0.0.1:8000/mcp", transport=TRANSPORT_HTTP
        )
        self.assertEqual(config.label, "http://127.0.0.1:8000/mcp")


@unittest.skipUnless(available(), "未安装 mcp 依赖")
class HttpClientTests(unittest.TestCase):
    """真实 HTTP 连接：起本地 server，走完连接 → 调用 → 关闭。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.port = free_port()
        cls.log = tempfile.TemporaryFile()
        cls.proc = subprocess.Popen(
            [sys.executable, str(HTTP_SERVER), "--port", str(cls.port)],
            stdout=cls.log,
            stderr=subprocess.STDOUT,
        )
        if not wait_port(cls.port):
            output = cls._server_output()
            cls.tearDownClass()
            raise unittest.SkipTest(f"HTTP fixture 未就绪：{output}")

    @classmethod
    def tearDownClass(cls) -> None:
        proc = getattr(cls, "proc", None)
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        log = getattr(cls, "log", None)
        if log is not None:
            log.close()

    @classmethod
    def _server_output(cls) -> str:
        log = getattr(cls, "log", None)
        if log is None:
            return ""
        try:
            log.seek(0)
            return log.read().decode("utf-8", "replace")[-2000:]
        except (OSError, ValueError):
            return ""

    def setUp(self) -> None:
        self.manager = McpClientManager()

    def tearDown(self) -> None:
        self.manager.close_all()

    def _config(self, **kwargs) -> McpServerConfig:
        return McpServerConfig.create(
            "echo-http",
            url=f"http://127.0.0.1:{self.port}/mcp",
            transport=TRANSPORT_HTTP,
            timeout=30,
            **kwargs,
        )

    def test_connect_list_call_close(self) -> None:
        config = self._config()
        statuses = self.manager.connect_all([config])
        self.assertTrue(statuses[0].connected, statuses[0].error)

        self.assertEqual({tool.name for tool in self.manager.tools}, {"add", "echo"})

        text, is_error = self.manager.call_tool(config.id, "add", {"a": 2, "b": 40})
        self.assertFalse(is_error, text)
        self.assertIn("42", text)

        text, is_error = self.manager.call_tool(config.id, "echo", {"text": "内网"})
        self.assertFalse(is_error, text)
        self.assertIn("内网", text)

    def test_wrong_path_reports_actionable_error(self) -> None:
        config = McpServerConfig.create(
            "wrong-path",
            url=f"http://127.0.0.1:{self.port}/wrong",
            transport=TRANSPORT_HTTP,
            timeout=10,
        )
        status = self.manager.connect_all([config])[0]
        self.assertFalse(status.connected)
        # 错误要被展开成可读文本，而不是 "unhandled errors in a TaskGroup"
        self.assertNotIn("TaskGroup", status.error)
        self.assertIn("端点不存在", status.error)

    def test_http_and_stdio_coexist(self) -> None:
        bad = McpServerConfig.create(
            "dead-http", url="http://127.0.0.1:1/mcp", transport=TRANSPORT_HTTP, timeout=5
        )
        good = McpServerConfig.create(
            "echo-stdio", sys.executable, args=[str(STDIO_SERVER)], timeout=60
        )
        statuses = self.manager.connect_all([bad, good])
        by_name = {status.config.name: status for status in statuses}
        self.assertFalse(by_name["dead-http"].connected)
        self.assertTrue(by_name["dead-http"].error)
        self.assertTrue(by_name["echo-stdio"].connected, by_name["echo-stdio"].error)
        self.assertEqual(
            {tool.name for tool in self.manager.tools}, {"add", "echo", "fail"}
        )

    def test_close_all_is_idempotent(self) -> None:
        self.manager.connect_all([self._config()])
        self.manager.close_all()
        self.manager.close_all()
        self.assertEqual(self.manager.tools, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
