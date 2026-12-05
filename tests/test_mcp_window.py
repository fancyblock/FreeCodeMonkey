"""主窗口的 MCP 生命周期：启动后台连接、工具注入、关闭时断开。

运行：.venv\\Scripts\\python.exe tests\\test_mcp_window.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PyQt6.QtCore import QEventLoop, QSettings, QTimer
from PyQt6.QtWidgets import QApplication

from app.config import Settings
from app.core import ProviderManager
from app.mcp import McpClientManager, McpServerConfig, McpServerStore, available
from app.mcp.tools import build_mcp_tools
from app.ui import MainWindow
from store_support import workspace_store_factory

SERVER = Path(__file__).resolve().parent / "fixtures" / "echo_mcp_server.py"


@unittest.skipUnless(available(), "未安装 mcp 依赖")
class McpWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls._stores: list[tempfile.TemporaryDirectory] = []

    @classmethod
    def tearDownClass(cls) -> None:
        for directory in cls._stores:
            directory.cleanup()

    def _make_window(self, settings: Settings) -> MainWindow:
        store_dir = tempfile.TemporaryDirectory()
        type(self)._stores.append(store_dir)
        factory = workspace_store_factory(Path(store_dir.name))
        return MainWindow(settings, ProviderManager(settings), factory)

    def _wait_for_mcp(self, window: MainWindow, timeout_ms: int = 60_000) -> None:
        handle = window._mcp_handle
        if handle is None:
            return
        loop = QEventLoop()
        handle.worker.result.connect(lambda _: loop.quit())
        handle.worker.failed.connect(lambda _: loop.quit())
        QTimer.singleShot(timeout_ms, loop.quit)
        loop.exec()

    def test_startup_connects_then_closes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            qsettings = QSettings(
                str(Path(tmp) / "settings.ini"), QSettings.Format.IniFormat
            )
            settings = Settings(qsettings)
            settings.workspace_root = tmp
            config = McpServerConfig.create(
                "echo", sys.executable, args=[str(SERVER)], timeout=60
            )
            settings.mcp_servers_json = McpServerStore.dumps([config])

            window = self._make_window(settings)
            self._wait_for_mcp(window)

            names = {tool.name for tool in window._mcp.tools}
            self.assertEqual(names, {"add", "echo", "fail"})
            # 工具能被适配成模型可见的 schema
            schemas = [tool.name for tool in build_mcp_tools(window._mcp)]
            self.assertIn("mcp__echo__add", schemas)

            window.close()
            self.assertEqual(window._mcp.tools, [])

    def test_no_config_means_no_thread(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            qsettings = QSettings(
                str(Path(tmp) / "settings.ini"), QSettings.Format.IniFormat
            )
            settings = Settings(qsettings)
            settings.workspace_root = tmp
            window = self._make_window(settings)
            # 没有配置就不该为一次空连接起后台线程
            self.assertIsNone(window._mcp_handle)
            window.close()

    def test_manager_close_is_idempotent(self) -> None:
        manager = McpClientManager()
        manager.close_all()
        manager.close_all()
        self.assertEqual(manager.tools, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
