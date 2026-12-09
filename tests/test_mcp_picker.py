"""顶栏 MCP 下拉：状态展示、开关写回配置、以及「配置…」入口。

运行：.venv\\Scripts\\python.exe tests\\test_mcp_picker.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtWidgets import QApplication

from app.config import Settings
from app.core import ProviderManager
from app.mcp import McpServerConfig, McpServerStatus, McpServerStore
from app.ui import MainWindow
from app.ui.widgets import McpPicker
from store_support import workspace_store_factory


class McpPickerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def _texts(self, picker: McpPicker) -> list[str]:
        return [
            picker._list.item(row).text() for row in range(picker._list.count())
        ]

    def test_button_and_item_text(self) -> None:
        picker = McpPicker()
        online = McpServerConfig.create("fs", "npx", ["-y", "x"])
        disabled = McpServerConfig.create(
            "docs", url="http://127.0.0.1:8000/mcp", transport="http", enabled=False
        )
        broken = McpServerConfig.create("bad", "npx", ["-y", "y"])
        statuses = [
            McpServerStatus(config=online, connected=True, tools=[]),
            McpServerStatus(config=broken, error="连接被拒绝"),
        ]

        picker.set_servers([online, disabled, broken], statuses)

        # 分母是配置总数，分子只算真正连上的
        self.assertEqual(picker.text(), "MCP 1/3")
        self.assertEqual(
            self._texts(picker),
            ["fs  ·  0 个工具", "docs  ·  已禁用", "bad  ·  连接失败"],
        )
        # 报错细节不该塞进列表，放 tooltip 里
        self.assertIn("连接被拒绝", picker._list.item(2).toolTip())

    def test_empty_config_list(self) -> None:
        picker = McpPicker()
        picker.set_servers([], [])
        self.assertEqual(picker.text(), "MCP")
        self.assertEqual(self._texts(picker), ["还没有配置 MCP Server"])

    def test_toggle_writes_settings_and_reloads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(
                QSettings(str(Path(tmp) / "settings.ini"), QSettings.Format.IniFormat)
            )
            settings.workspace_root = tmp
            config = McpServerConfig.create("fs", "npx", ["-y", "x"], enabled=False)
            settings.mcp_servers_json = McpServerStore.dumps([config])

            window = MainWindow(
                settings,
                ProviderManager(settings),
                workspace_store_factory(Path(tmp)),
            )
            try:
                reloads: list[bool] = []
                # 不真的去拉子进程：只看有没有按需触发重连
                window._reload_mcp = lambda: reloads.append(True)

                item = window._mcp_picker._list.item(0)
                self.assertEqual(item.checkState(), Qt.CheckState.Unchecked)

                item.setCheckState(Qt.CheckState.Checked)
                self.assertTrue(
                    McpServerStore.loads(settings.mcp_servers_json)[0].enabled
                )
                self.assertEqual(reloads, [True])
                # 打开后立刻显示「未连接」，不必等后台连接回来
                self.assertEqual(
                    window._mcp_picker._list.item(0).text(), "fs  ·  未连接"
                )

                item.setCheckState(Qt.CheckState.Unchecked)
                self.assertFalse(
                    McpServerStore.loads(settings.mcp_servers_json)[0].enabled
                )
                self.assertEqual(len(reloads), 2)
            finally:
                window.close()

    def test_manage_action_emits_signal(self) -> None:
        picker = McpPicker()
        fired: list[bool] = []
        picker.manage_requested.connect(lambda: fired.append(True))
        picker._manage_action.trigger()
        self.assertEqual(fired, [True])


if __name__ == "__main__":
    unittest.main(verbosity=2)
