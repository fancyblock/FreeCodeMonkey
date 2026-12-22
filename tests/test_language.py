"""语言设置与菜单切换测试：不弹真实窗口，也不真的重启进程。

运行：.venv\\Scripts\\python.exe tests\\test_language.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication

from app import i18n
from app.config import Settings
from app.core import ProviderManager
from app.ui import MainWindow
from app.ui.relaunch import relaunch_command
from store_support import workspace_store_factory


class LanguageSettingsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        qsettings = QSettings(
            str(Path(self._tmp.name) / "settings.ini"), QSettings.Format.IniFormat
        )
        self.settings = Settings(qsettings)

    def test_locale_defaults_to_chinese_and_persists(self) -> None:
        self.assertEqual(self.settings.locale, "zh-CN")
        self.settings.locale = "en-US"
        self.assertEqual(self.settings.locale, "en-US")

    def test_locale_accepts_aliases_and_rejects_unknown_values(self) -> None:
        self.settings.locale = "en"
        self.assertEqual(self.settings.locale, "en-US")
        self.settings.locale = "zh_CN"
        self.assertEqual(self.settings.locale, "zh-CN")
        self.settings.locale = "fr-FR"
        self.assertEqual(self.settings.locale, "zh-CN")

    def test_relaunch_command_in_dev_and_frozen_modes(self) -> None:
        self.assertEqual(
            relaunch_command(
                argv=["main.py", "--flag"], executable="python.exe", frozen=False
            ),
            ("python.exe", ["main.py", "--flag"]),
        )
        self.assertEqual(
            relaunch_command(
                argv=["C:/apps/FreeCodeMonkey.exe", "--flag"],
                executable="C:/apps/FreeCodeMonkey.exe",
                frozen=True,
            ),
            ("C:/apps/FreeCodeMonkey.exe", ["--flag"]),
        )


class LanguageMenuTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        qsettings = QSettings(
            str(Path(self._tmp.name) / "settings.ini"), QSettings.Format.IniFormat
        )
        self.settings = Settings(qsettings)
        self.settings.workspace_root = self._tmp.name
        # 会话文件写到单独的临时目录，避免在工作区留测试数据
        store_dir = tempfile.TemporaryDirectory()
        self.addCleanup(store_dir.cleanup)
        factory = workspace_store_factory(Path(store_dir.name))
        self.window = MainWindow(
            self.settings, ProviderManager(self.settings), factory
        )
        self.addCleanup(self.window.close)

    def tearDown(self) -> None:
        os.environ.pop(i18n.LOCALE_ENV, None)
        i18n.set_locale(None)
        i18n.reload_strings()

    def test_language_menu_lists_locales_and_checks_current(self) -> None:
        menu = self.window._language_menu
        self.assertEqual(menu.title(), "语言")
        actions = self.window._language_actions
        self.assertEqual(set(actions), {"zh-CN", "en-US"})
        self.assertEqual(actions["zh-CN"].text(), "简体中文")
        self.assertEqual(actions["en-US"].text(), "English")
        self.assertTrue(actions["zh-CN"].isChecked())
        self.assertFalse(actions["en-US"].isChecked())
        self.assertTrue(actions["zh-CN"].isCheckable())
        self.assertTrue(actions["en-US"].isCheckable())

    def test_selecting_language_saves_setting_and_prompts_for_restart(self) -> None:
        with patch.object(
            self.window, "_confirm_language_restart", return_value=False
        ) as confirm:
            self.window._language_actions["en-US"].trigger()
        self.assertEqual(self.settings.locale, "en-US")
        self.assertTrue(self.window._language_actions["en-US"].isChecked())
        confirm.assert_called_once_with("English")
        self.assertEqual(
            self.window.statusBar().currentMessage(),
            i18n.tr("ui.main_window.MainWindow._on_language_selected.6"),
        )

    def test_selecting_current_language_is_a_no_op(self) -> None:
        with patch.object(
            self.window, "_confirm_language_restart"
        ) as confirm:
            self.window._language_actions["zh-CN"].trigger()
        confirm.assert_not_called()
        self.assertEqual(self.settings.locale, "zh-CN")

    def test_confirming_restart_launches_new_process_and_quits(self) -> None:
        fake_app = MagicMock()
        with (
            patch.object(
                self.window, "_confirm_language_restart", return_value=True
            ),
            patch("app.ui.main_window.relaunch", return_value=True) as relaunch,
            patch("app.ui.main_window.QApplication") as app_cls,
        ):
            app_cls.instance.return_value = fake_app
            self.window._on_language_selected("en-US")
        self.assertEqual(self.settings.locale, "en-US")
        relaunch.assert_called_once_with()
        fake_app.quit.assert_called_once_with()

    def test_failed_restart_shows_warning(self) -> None:
        with (
            patch.object(
                self.window, "_confirm_language_restart", return_value=True
            ),
            patch("app.ui.main_window.relaunch", return_value=False),
            patch("app.ui.main_window.QMessageBox.warning") as warning,
        ):
            self.window._on_language_selected("en-US")
        warning.assert_called_once()
        self.assertEqual(self.settings.locale, "en-US")

    def test_english_ui_uses_english_menu_labels(self) -> None:
        self.settings.locale = "en-US"
        i18n.set_locale("en-US")
        factory = self.window._store_factory
        window = MainWindow(
            self.settings, ProviderManager(self.settings), factory
        )
        self.addCleanup(window.close)
        menu_titles = [a.text() for a in window.menuBar().actions()]
        self.assertEqual(menu_titles, ["File", "Edit", "Language", "Help"])
        self.assertEqual(window._language_menu.title(), "Language")
        self.assertTrue(window._language_actions["en-US"].isChecked())
        self.assertEqual(window._clear_action.text(), "Clear Conversation")


if __name__ == "__main__":
    unittest.main()
