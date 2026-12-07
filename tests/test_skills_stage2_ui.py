"""二期界面：选择器、目录热更新、自动匹配开关与窗口联动。

offscreen 运行，不需要显示器或模型：
.venv\\Scripts\\python.exe tests\\test_skills_stage2_ui.py
"""

from __future__ import annotations

import os
import shutil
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
from app.ui.skills_watcher import SkillsWatcher
from app.ui.widgets.skill_picker import SkillPicker


def make_skill(base: Path, name: str, *, triggers: str = "") -> None:
    directory = base / name
    directory.mkdir(parents=True, exist_ok=True)
    meta = f"---\nname: {name}\ndescription: {name} 的说明\n"
    if triggers:
        meta += f"triggers: {triggers}\n"
    (directory / "SKILL.md").write_text(
        meta + "---\n\n## 指令\n按规范执行。\n", encoding="utf-8"
    )


class Stage2UiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.base = base
        self.root = base / "workspace"
        self.root.mkdir()
        self.user = base / "user"
        self.user_skills = self.user / "skills"
        self.workspace_skills = workspace_skills_dir(self.root)
        make_skill(self.workspace_skills, "review", triggers="[代码审查, review]")
        make_skill(self.workspace_skills, "deploy")
        make_skill(self.user_skills, "global-one")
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

    def _window(self) -> MainWindow:
        # 别让窗口扫到真实用户目录里的 skill
        with patch(
            "app.ui.main_window.QStandardPaths.writableLocation",
            return_value=str(self.user),
        ):
            return MainWindow(self.settings, ProviderManager(self.settings))

    # ---- 选择器 ----
    def test_picker_hides_without_skills_and_tracks_selection(self) -> None:
        picker = SkillPicker()
        self.assertFalse(picker.isVisible())  # 未加入布局时 setVisible 仍改标志位
        picker.set_skills(self.registry.enabled)
        self.assertEqual(picker._list.count(), 3)
        self.assertEqual(picker.text(), "Skills")
        item = next(
            picker._list.item(i)
            for i in range(picker._list.count())
            if "review" in picker._list.item(i).text()
        )
        item.setCheckState(Qt.CheckState.Checked)
        self.assertEqual(picker.selected(), ["review"])
        self.assertEqual(picker.text(), "Skills (1)")

    def test_picker_drops_stale_selection_and_keeps_valid(self) -> None:
        picker = SkillPicker()
        picker.set_skills(self.registry.enabled)
        picker.select(["review", "deploy"])
        self.registry.refresh(disabled={"workspace:deploy"})
        picker.set_skills(self.registry.enabled)
        self.assertEqual(picker.selected(), ["review"])
        picker.clear()
        self.assertEqual(picker.selected(), [])

    def test_picker_select_is_additive(self) -> None:
        picker = SkillPicker()
        picker.set_skills(self.registry.enabled)
        picker.select(["review"])
        picker.select(["review", "deploy"])
        self.assertEqual(picker.selected(), ["review", "deploy"])

    # ---- 目录监听 ----
    def test_watcher_creates_dirs_and_watches_skill_files(self) -> None:
        target = self.base / "fresh"
        watcher = SkillsWatcher([target], debounce_ms=20)
        self.assertTrue(target.is_dir())
        self.assertTrue(watcher.watching(target))
        make_skill(target, "s1")
        watcher.rebind()
        self.assertTrue(watcher.watching(target / "s1" / "SKILL.md"))
        watcher.stop()

    def test_watcher_rebind_drops_deleted_skill(self) -> None:
        watcher = SkillsWatcher([self.workspace_skills], debounce_ms=20)
        self.assertTrue(watcher.watching(self.workspace_skills / "review" / "SKILL.md"))
        shutil.rmtree(self.workspace_skills / "review")
        watcher.rebind()
        self.assertFalse(watcher.watching(self.workspace_skills / "review"))
        watcher.stop()

    def test_watcher_debounces_changes(self) -> None:
        watcher = SkillsWatcher([self.workspace_skills], debounce_ms=100)
        received: list[int] = []
        watcher.changed.connect(lambda: received.append(1))
        watcher._on_change("whatever")
        self.assertEqual(received, [])
        self.assertTrue(watcher._timer.isActive())
        watcher.stop()

    def test_watcher_set_dirs_rebinds_after_workspace_switch(self) -> None:
        other = self.base / "other-skills"
        watcher = SkillsWatcher([self.workspace_skills], debounce_ms=20)
        watcher.set_dirs([other])
        self.assertTrue(other.is_dir())
        self.assertFalse(watcher.watching(self.workspace_skills))
        watcher.stop()

    # ---- 设置页 ----
    def test_auto_match_defaults_off_and_persists(self) -> None:
        self.assertFalse(self.settings.skills_auto_match)
        dialog = self._dialog()
        dialog._skills_page._auto_match.setChecked(True)
        dialog.accept()
        self.assertTrue(self.settings.skills_auto_match)
        dialog.close()

    def test_refresh_skills_preserves_uncommitted_checks(self) -> None:
        dialog = self._dialog()
        page = dialog._skills_page
        for index in range(page._list.count()):
            item = page._list.item(index)
            if "review" in item.text():
                item.setCheckState(Qt.CheckState.Unchecked)
        dialog.refresh_skills()
        states = {
            page._list.item(i).data(Qt.ItemDataRole.UserRole):
                page._list.item(i).checkState()
            for i in range(page._list.count())
        }
        self.assertEqual(states["workspace:review"], Qt.CheckState.Unchecked)
        self.assertNotIn("workspace:review", self.settings.disabled_skills_json)
        dialog.close()

    def test_preview_shows_triggers(self) -> None:
        dialog = self._dialog()
        page = dialog._skills_page
        for index in range(page._list.count()):
            if "review" in page._list.item(index).text():
                page._list.setCurrentRow(index)
                break
        self.assertIn("触发词：", page._preview.toPlainText())
        dialog.close()

    # ---- 主窗口联动 ----
    def test_window_syncs_picker_and_clears_on_new_session(self) -> None:
        window = self._window()
        try:
            picker = window._prompt_input._skill_picker
            self.assertEqual(picker._list.count(), 3)
            item = next(
                picker._list.item(i)
                for i in range(picker._list.count())
                if "review" in picker._list.item(i).text()
            )
            item.setCheckState(Qt.CheckState.Checked)
            self.assertEqual(window._prompt_input.selected_skills(), ["review"])
            window._on_new_session()
            self.assertEqual(window._prompt_input.selected_skills(), [])
        finally:
            window.close()

    def test_watcher_is_installed_on_window_and_rebinds_on_switch(self) -> None:
        window = self._window()
        try:
            self.assertTrue(window._skills_watcher.watching(self.workspace_skills))
            other = self.base / "other-workspace"
            other.mkdir()
            window._apply_workspace(other)
            self.assertFalse(window._skills_watcher.watching(self.workspace_skills))
            self.assertTrue(
                window._skills_watcher.watching(workspace_skills_dir(other))
            )
            self.assertEqual(window._prompt_input.selected_skills(), [])
        finally:
            window.close()

    def test_resolve_selected_skills_manual_first(self) -> None:
        window = self._window()
        try:
            # 开关默认关：命中也不预选
            self.assertEqual(window._resolve_selected_skills("请做代码审查"), ([], False))
            window._settings.skills_auto_match = True
            names, auto = window._resolve_selected_skills("请做代码审查")
            self.assertEqual(names, ["review"])
            self.assertTrue(auto)
            self.assertEqual(window._prompt_input.selected_skills(), ["review"])
            # 手动勾选优先，不再预选
            window._prompt_input.clear_skill_selection()
            window._prompt_input.preload_skills(["deploy"])
            self.assertEqual(
                window._resolve_selected_skills("请做代码审查"), (["deploy"], False)
            )
        finally:
            window.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
