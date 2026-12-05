"""离线验证 MCP 客户端：配置编解码、异步桥接、真实 stdio 连接。

不依赖网络：fixture server 用本机 Python 子进程拉起。
运行：.venv\\Scripts\\python.exe tests\\test_mcp_client.py
"""

from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.mcp import (
    AsyncBridge,
    BridgeError,
    BridgeTimeout,
    McpClientManager,
    McpServerConfig,
    McpServerStore,
    available,
    format_args,
    format_env,
    parse_args,
    parse_env,
)

SERVER = Path(__file__).resolve().parent / "fixtures" / "echo_mcp_server.py"


class ConfigTests(unittest.TestCase):
    """配置模型的编解码与文本互转。"""

    def test_roundtrip(self) -> None:
        config = McpServerConfig.create(
            "filesystem",
            "npx",
            args=["-y", "@modelcontextprotocol/server-filesystem", "E:/tmp"],
            env={"FOO": "bar"},
            timeout=30,
        )
        loaded = McpServerStore.loads(McpServerStore.dumps([config]))
        self.assertEqual(len(loaded), 1)
        restored = loaded[0]
        self.assertEqual(restored.id, config.id)
        self.assertEqual(restored.name, "filesystem")
        self.assertEqual(restored.args, config.args)
        self.assertEqual(restored.env, {"FOO": "bar"})
        self.assertEqual(restored.timeout, 30)
        self.assertEqual(restored.transport, "stdio")

    def test_dirty_entries_are_skipped(self) -> None:
        raw = (
            '[{"name":"无命令"}, "不是对象",'
            ' {"id":"a1","name":"ok","command":"npx","args":"--flag",'
            '  "env":{"A":"1"},"timeout":"abc","enabled":false}]'
        )
        loaded = McpServerStore.loads(raw)
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0].name, "ok")
        # 单个字符串参数与非法 timeout 都要能兜住
        self.assertEqual(loaded[0].args, ["--flag"])
        self.assertEqual(loaded[0].timeout, 120)
        self.assertFalse(loaded[0].enabled)

    def test_invalid_json(self) -> None:
        self.assertEqual(McpServerStore.loads("{"), [])
        self.assertEqual(McpServerStore.loads(""), [])

    def test_timeout_is_clamped(self) -> None:
        config = McpServerConfig.create("x", "cmd", timeout=1)
        self.assertEqual(config.call_timeout, 5)
        config.timeout = 99999
        self.assertEqual(config.call_timeout, 3600)

    def test_env_text_roundtrip(self) -> None:
        text = "# 注释\nFOO=1\n\nBAR = 两个词\n坏行\n"
        env = parse_env(text)
        self.assertEqual(env, {"FOO": "1", "BAR": "两个词"})
        self.assertEqual(parse_env(format_env(env)), env)

    def test_args_text_roundtrip(self) -> None:
        # 每行一个参数：带空格的 Windows 路径不该被拆开
        args = ["-y", "C:\\Program Files\\x y", "--flag"]
        self.assertEqual(parse_args(format_args(args)), args)


class BridgeTests(unittest.TestCase):
    """异步桥接：返回值、异常、超时与关闭。"""

    def setUp(self) -> None:
        self.bridge = AsyncBridge(name="test-mcp-loop")
        self.bridge.start()

    def tearDown(self) -> None:
        self.bridge.shutdown()

    def test_submit_returns_value(self) -> None:
        async def work() -> str:
            await asyncio.sleep(0)
            return "ok"

        self.assertEqual(self.bridge.submit(work, timeout=5), "ok")

    def test_submit_propagates_exception(self) -> None:
        async def boom() -> None:
            raise ValueError("坏了")

        with self.assertRaises(ValueError):
            self.bridge.submit(boom, timeout=5)

    def test_submit_timeout(self) -> None:
        async def slow() -> None:
            await asyncio.sleep(0.5)

        with self.assertRaises(BridgeTimeout):
            self.bridge.submit(slow, timeout=0.1)

    def test_submit_after_shutdown(self) -> None:
        bridge = AsyncBridge(name="test-mcp-loop-closed")
        bridge.start()
        self.assertTrue(bridge.shutdown())

        async def work() -> None:
            return None

        with self.assertRaises(BridgeError):
            bridge.submit(work, timeout=1)

    def test_start_is_idempotent(self) -> None:
        self.bridge.start()
        async def work() -> int:
            return 1

        self.assertEqual(self.bridge.submit(work, timeout=5), 1)


@unittest.skipUnless(available(), "未安装 mcp 依赖")
class ClientTests(unittest.TestCase):
    """真实 stdio 连接：拉起 fixture server，走完连接 → 调用 → 关闭。"""

    def setUp(self) -> None:
        self.manager = McpClientManager()

    def tearDown(self) -> None:
        self.manager.close_all()

    def _config(self, **kwargs) -> McpServerConfig:
        return McpServerConfig.create(
            "echo", sys.executable, args=[str(SERVER)], timeout=60, **kwargs
        )

    def test_connect_list_call_close(self) -> None:
        config = self._config()
        statuses = self.manager.connect_all([config])
        self.assertEqual(len(statuses), 1)
        self.assertTrue(statuses[0].connected, statuses[0].error)

        names = {tool.name for tool in self.manager.tools}
        self.assertEqual(names, {"add", "echo", "fail"})

        text, is_error = self.manager.call_tool(config.id, "add", {"a": 2, "b": 3})
        self.assertFalse(is_error, text)
        self.assertIn("5", text)

        text, is_error = self.manager.call_tool(config.id, "echo", {"text": "你好"})
        self.assertFalse(is_error, text)
        self.assertIn("你好", text)

    def test_tool_error_is_reported(self) -> None:
        config = self._config()
        self.manager.connect_all([config])
        text, is_error = self.manager.call_tool(config.id, "fail", {})
        # server 端异常由 SDK 收敛成 isError，具体消息取决于 server 实现
        self.assertTrue(is_error)
        self.assertTrue(text.strip())

    def test_unknown_tool_is_reported(self) -> None:
        config = self._config()
        self.manager.connect_all([config])
        text, is_error = self.manager.call_tool(config.id, "不存在", {})
        self.assertTrue(is_error, text)

    def test_bad_command_does_not_break_others(self) -> None:
        broken = McpServerConfig.create("broken", "definitely-not-a-command-xyz")
        good = self._config()
        statuses = self.manager.connect_all([broken, good])
        by_name = {status.config.name: status for status in statuses}
        self.assertFalse(by_name["broken"].connected)
        self.assertTrue(by_name["broken"].error)
        self.assertTrue(by_name["echo"].connected, by_name["echo"].error)

    def test_disabled_server_is_not_started(self) -> None:
        config = self._config(enabled=False)
        statuses = self.manager.connect_all([config])
        self.assertFalse(statuses[0].connected)
        self.assertEqual(self.manager.tools, [])

    def test_close_all_is_idempotent(self) -> None:
        self.manager.connect_all([self._config()])
        self.manager.close_all()
        self.manager.close_all()
        self.assertEqual(self.manager.tools, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
