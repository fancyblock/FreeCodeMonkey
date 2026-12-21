"""设置对话框的 MCP 页：页签结构、校验拦截、落盘与真实探测。

运行：.venv\\Scripts\\python.exe tests\\test_mcp_settings.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication

from app.config import Settings
from app.constants import THEME_DARK, THEME_LIGHT
from app.core import ProviderManager
from app.mcp import (
    TRANSPORT_HTTP,
    McpClientManager,
    McpServerConfig,
    McpServerStore,
    available,
)
from app.ui.dialogs.mcp_page import probe_server
from app.ui.dialogs.settings_dialog import SettingsDialog
from app.ui.theme import LIGHT, apply_theme, palette

SERVER = Path(__file__).resolve().parent / "fixtures" / "echo_mcp_server.py"


class McpSettingsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        qsettings = QSettings(
            str(Path(self._tmp.name) / "settings.ini"), QSettings.Format.IniFormat
        )
        self.settings = Settings(qsettings)
        self.mcp = McpClientManager()

    def tearDown(self) -> None:
        self.mcp.close_all()
        self._tmp.cleanup()

    def _dialog(self) -> SettingsDialog:
        return SettingsDialog(ProviderManager(self.settings), self.mcp, self.settings)

    def test_has_five_tabs(self) -> None:
        dialog = self._dialog()
        self.assertEqual(dialog._tabs.count(), 5)
        self.assertEqual(dialog._tabs.tabText(0), "LLM Provider")
        self.assertEqual(dialog._tabs.tabText(1), "MCP Server")
        self.assertEqual(dialog._tabs.tabText(2), "Skills")
        self.assertEqual(dialog._tabs.tabText(3), "规则")
        self.assertEqual(dialog._tabs.tabText(4), "外观")
        dialog.close()

    def test_theme_preview_commit_and_cancel(self) -> None:
        # 预览立即生效，「完成」落盘
        dialog = self._dialog()
        try:
            self.assertEqual(self.settings.theme_mode, "system")
            combo = dialog._theme_combo
            combo.setCurrentIndex(combo.findData(THEME_DARK))
            self.assertEqual(palette().name, "dark")
            dialog.accept()
            self.assertEqual(self.settings.theme_mode, THEME_DARK)
        finally:
            apply_theme(self.app, LIGHT)

        # 「取消」还原预览，不改变已保存的模式
        dialog2 = self._dialog()
        try:
            combo = dialog2._theme_combo
            combo.setCurrentIndex(combo.findData(THEME_LIGHT))
            self.assertEqual(palette().name, "light")
            dialog2.reject()
            self.assertEqual(self.settings.theme_mode, THEME_DARK)
            self.assertEqual(palette().name, "dark")
        finally:
            apply_theme(self.app, LIGHT)

    def test_add_and_commit(self) -> None:
        dialog = self._dialog()
        page = dialog._mcp_page
        page._on_add()
        page._name_edit.setText("filesystem")
        page._command_edit.setText("npx")
        page._args_edit.setPlainText("-y\n@modelcontextprotocol/server-filesystem\nE:/tmp")
        page._env_edit.setPlainText("FOO=1")
        page._timeout_spin.setValue(45)
        dialog.accept()

        configs = McpServerStore.loads(self.settings.mcp_servers_json)
        self.assertEqual(len(configs), 1)
        self.assertEqual(configs[0].name, "filesystem")
        self.assertEqual(configs[0].command, "npx")
        self.assertEqual(
            configs[0].args, ["-y", "@modelcontextprotocol/server-filesystem", "E:/tmp"]
        )
        self.assertEqual(configs[0].env, {"FOO": "1"})
        self.assertEqual(configs[0].timeout, 45)

    def test_missing_command_blocks_save(self) -> None:
        dialog = self._dialog()
        page = dialog._mcp_page
        page._on_add()
        page._name_edit.setText("空命令")
        dialog.accept()

        self.assertEqual(self.settings.mcp_servers_json, "[]")
        self.assertIn("启动命令", page._test_result.text())
        # 校验失败时窗口不该关闭
        self.assertEqual(dialog.result(), 0)

    def test_duplicate_names_block_save(self) -> None:
        dialog = self._dialog()
        page = dialog._mcp_page
        for _ in range(2):
            page._on_add()
            page._name_edit.setText("同名")
            page._command_edit.setText("npx")
        dialog.accept()

        self.assertEqual(self.settings.mcp_servers_json, "[]")
        self.assertIn("不能重复", page._test_result.text())
        self.assertEqual(dialog.result(), 0)

    def test_loads_existing_configs(self) -> None:
        config = McpServerConfig.create("已有", "npx", args=["-y", "pkg"])
        self.settings.mcp_servers_json = McpServerStore.dumps([config])
        dialog = self._dialog()
        page = dialog._mcp_page
        self.assertEqual(page._list.count(), 1)
        self.assertEqual(page._name_edit.text(), "已有")
        self.assertEqual(page._args_edit.toPlainText(), "-y\npkg")
        dialog.close()

    def test_delete_removes_config(self) -> None:
        config = McpServerConfig.create("删我", "npx")
        self.settings.mcp_servers_json = McpServerStore.dumps([config])
        dialog = self._dialog()
        page = dialog._mcp_page
        page._on_delete()
        dialog.accept()
        self.assertEqual(McpServerStore.loads(self.settings.mcp_servers_json), [])

    @unittest.skipUnless(available(), "未安装 mcp 依赖")
    def test_probe_reports_tools(self) -> None:
        config = McpServerConfig.create(
            "echo", sys.executable, args=[str(SERVER)], timeout=60
        )
        status = probe_server(config)
        self.assertTrue(status.connected, status.error)
        self.assertEqual({tool.name for tool in status.tools}, {"add", "echo", "fail"})

    def test_probe_rejects_missing_command(self) -> None:
        dialog = self._dialog()
        page = dialog._mcp_page
        page._on_add()
        page._name_edit.setText("没命令")
        page._on_test()
        self.assertIn("配置不完整", page._test_result.text())
        dialog.close()

    # ---- http 传输 ----
    def test_http_fields_switch_with_transport(self) -> None:
        dialog = self._dialog()
        page = dialog._mcp_page
        page._on_add()
        # 默认 stdio：命令组可见，地址行隐藏
        self.assertTrue(page._form.isRowVisible(2))
        self.assertFalse(page._form.isRowVisible(6))

        page._transport_combo.setCurrentIndex(
            page._transport_combo.findData(TRANSPORT_HTTP)
        )
        self.assertFalse(page._form.isRowVisible(2))
        self.assertTrue(page._form.isRowVisible(6))
        dialog.close()

    def test_http_config_is_saved(self) -> None:
        dialog = self._dialog()
        page = dialog._mcp_page
        page._on_add()
        page._name_edit.setText("内网工具")
        page._transport_combo.setCurrentIndex(
            page._transport_combo.findData(TRANSPORT_HTTP)
        )
        page._url_edit.setText("http://127.0.0.1:8000/mcp")
        dialog.accept()

        configs = McpServerStore.loads(self.settings.mcp_servers_json)
        self.assertEqual(len(configs), 1)
        self.assertEqual(configs[0].transport, TRANSPORT_HTTP)
        self.assertEqual(configs[0].url, "http://127.0.0.1:8000/mcp")
        self.assertEqual(configs[0].command, "")

    def test_http_without_url_blocks_save(self) -> None:
        dialog = self._dialog()
        page = dialog._mcp_page
        page._on_add()
        page._name_edit.setText("缺地址")
        page._transport_combo.setCurrentIndex(
            page._transport_combo.findData(TRANSPORT_HTTP)
        )
        dialog.accept()

        self.assertEqual(self.settings.mcp_servers_json, "[]")
        self.assertIn("地址", page._test_result.text())
        self.assertEqual(dialog.result(), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
