"""Skills 设置页与窗口装配：页签、启停落盘、重新扫描、错误显示、工作区重扫。

offscreen 运行，不需要显示器或模型：
.venv\\Scripts\\python.exe tests\\test_skills_settings.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtWidgets import QApplication

from app.config import Settings
from app.core import ProviderManager
from app.mcp import McpClientManager
from app.skills import SkillRegistry, workspace_skills_dir
from app.ui import MainWindow
from app.ui.dialogs.settings_dialog import SettingsDialog
from store_support import workspace_store_factory


def make_skill(base: Path, name: str, body: str = "按规范执行。") -> None:
    directory = base / name
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {name} 的说明\n---\n\n{body}\n",
        encoding="utf-8",
    )


class SkillsSettingsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.root = base / "workspace"
        self.root.mkdir()
        self.user = base / "user"
        self.user_skills = self.user / "skills"
        make_skill(workspace_skills_dir(self.root), "review")
        make_skill(self.user_skills, "deploy")
        qsettings = QSettings(str(base / "settings.ini"), QSettings.Format.IniFormat)
        self.settings = Settings(qsettings)
        self.settings.workspace_root = str(self.root)
        self.registry = SkillRegistry(self.root, user_dir=self.user_skills)
        self.mcp = McpClientManager()

    def tearDown(self) -> None:
        self.mcp.close_all()
        self._tmp.cleanup()

    def _dialog(self) -> SettingsDialog:
        return SettingsDialog(
            ProviderManager(self.settings),
            self.mcp,
            self.settings,
            registry=self.registry,
        )

    def test_dialog_has_five_tabs(self) -> None:
        dialog = self._dialog()
        self.assertEqual(dialog._tabs.count(), 5)
        self.assertEqual(dialog._tabs.tabText(2), "Skills")
        self.assertEqual(dialog._tabs.tabText(3), "规则")
        dialog.close()

    def test_page_lists_skills_and_both_directories(self) -> None:
        dialog = self._dialog()
        page = dialog._skills_page
        self.assertEqual(page._list.count(), 2)
        labels = [page._list.item(i).text() for i in range(2)]
        self.assertTrue(any("review" in text and "工作区" in text for text in labels))
        self.assertTrue(any("deploy" in text and "用户级" in text for text in labels))
        self.assertIn(str(self.registry.workspace_dir), page._paths_label.text())
        self.assertIn(str(self.registry.user_dir), page._paths_label.text())
        dialog.close()

    def test_preview_shows_skill_body(self) -> None:
        dialog = self._dialog()
        page = dialog._skills_page
        page._list.setCurrentRow(0)
        text = page._preview.toPlainText()
        self.assertIn("按规范执行", text)
        self.assertIn("SKILL.md", text)
        dialog.close()

    def test_unchecking_persists_disabled_state(self) -> None:
        dialog = self._dialog()
        page = dialog._skills_page
        for index in range(page._list.count()):
            item = page._list.item(index)
            if "review" in item.text():
                item.setCheckState(Qt.CheckState.Unchecked)
        dialog.accept()
        self.assertIn("workspace:review", self.settings.disabled_skills_json)
        self.assertNotIn("review", [s.name for s in self.registry.enabled])
        self.assertEqual(self.registry.catalog_text().count("`deploy`"), 1)
        dialog.close()

    def test_rescan_picks_up_new_skill_without_writing_settings(self) -> None:
        dialog = self._dialog()
        page = dialog._skills_page
        before = self.settings.disabled_skills_json
        make_skill(workspace_skills_dir(self.root), "later")
        page._on_rescan()
        self.assertEqual(page._list.count(), 3)
        self.assertEqual(self.settings.disabled_skills_json, before)
        self.assertIn("已重新扫描", page._hint.text())
        dialog.close()

    def test_invalid_skill_is_reported(self) -> None:
        bad = workspace_skills_dir(self.root) / "broken"
        bad.mkdir(parents=True)
        (bad / "SKILL.md").write_text("没有 frontmatter", encoding="utf-8")
        self.registry.refresh()
        dialog = self._dialog()
        page = dialog._skills_page
        self.assertFalse(page._issues_label.isHidden())
        self.assertIn("broken", page._issues_label.text())
        self.assertEqual(page._list.count(), 2)  # 好的两个照常列出
        dialog.close()

    def test_main_window_scans_on_start_and_workspace_switch(self) -> None:
        store_dir = tempfile.TemporaryDirectory()
        try:
            factory = workspace_store_factory(Path(store_dir.name))
            # 别让窗口扫到真实用户目录里的 skill：把 AppDataLocation 指向临时目录
            with patch(
                "app.ui.main_window.QStandardPaths.writableLocation",
                return_value=str(self.user),
            ):
                window = MainWindow(self.settings, ProviderManager(self.settings), factory)
            self.assertEqual(
                sorted(s.name for s in window._skills.enabled), ["deploy", "review"]
            )
            other = Path(self._tmp.name) / "other"
            other.mkdir()
            make_skill(workspace_skills_dir(other), "other-skill")
            window._apply_workspace(other)
            self.assertEqual(
                [s.name for s in window._skills.enabled], ["deploy", "other-skill"]
            )
            window.close()
        finally:
            store_dir.cleanup()


if __name__ == "__main__":
    unittest.main(verbosity=2)
