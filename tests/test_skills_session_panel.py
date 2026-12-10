"""右侧 Skills 会话面板：勾选语义、会话隔离与提交链路过滤。

offscreen 运行，不需要显示器或模型：
.venv\\Scripts\\python.exe tests\\test_skills_session_panel.py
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

from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QLabel, QScrollArea

from app.config import Settings
from app.core import ProviderConfig, ProviderManager, ProviderStore
from app.mcp import McpClientManager
from app.skills import (
    SkillRegistry,
    dump_disabled,
    parse_disabled,
    workspace_skills_dir,
)
from app.ui import MainWindow
from app.ui.widgets.skill_panel import SkillPanel


def make_skill(base: Path, name: str, *, description: str = "", triggers: str = "") -> None:
    directory = base / name
    directory.mkdir(parents=True, exist_ok=True)
    meta = (
        f"---\nname: {name}\n"
        f"description: {description or name + ' 的说明'}\n"
    )
    if triggers:
        meta += f"triggers: {triggers}\n"
    (directory / "SKILL.md").write_text(
        meta + "---\n\n## 指令\n按规范执行。\n", encoding="utf-8"
    )


def names(skills) -> list[str]:
    return sorted(skill.name for skill in skills)


class _Signal:
    def connect(self, slot) -> None:
        pass


class _Stub:
    result = _Signal()
    failed = _Signal()


class _Thread:
    finished = _Signal()


class _Handle:
    """替掉真实线程，让 _on_submit 只走到构造 runtime 为止。"""

    worker = _Stub()
    thread = _Thread()


class _SkillFixture:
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
        make_skill(
            self.workspace_skills,
            "review",
            description="代码审查规范",
            triggers="[代码审查, review]",
        )
        make_skill(self.workspace_skills, "deploy")
        make_skill(self.user_skills, "global-one")
        self.settings = Settings(
            QSettings(str(base / "settings.ini"), QSettings.Format.IniFormat)
        )
        self.settings.workspace_root = str(self.root)
        # 提交路径需要一个可选中的 Provider；build_model 在用例里替换成桩
        config = ProviderConfig(
            id="p1",
            type="openai_compatible",
            values={"name": "fake", "api_key": "sk-test", "model": "fake-model"},
        )
        self.settings.providers_json = ProviderStore.dumps([config])
        self.settings.active_provider_id = "p1"
        self.mcp = McpClientManager()

    def tearDown(self) -> None:
        self.mcp.close_all()
        self._tmp.cleanup()

    def _registry(self, disabled=None) -> SkillRegistry:
        return SkillRegistry(self.root, user_dir=self.user_skills, disabled=disabled)

    def _window(self) -> MainWindow:
        # 别让窗口扫到真实用户目录里的 skill
        with patch(
            "app.ui.main_window.QStandardPaths.writableLocation",
            return_value=str(self.user),
        ):
            return MainWindow(self.settings, ProviderManager(self.settings))


class SkillPanelTest(_SkillFixture, unittest.TestCase):
    def test_lists_all_scopes_and_greys_disabled(self) -> None:
        registry = self._registry(disabled={"workspace:deploy"})
        panel = SkillPanel()
        panel.set_skills(registry.skills, registry.disabled)

        self.assertIsInstance(panel._scroll, QScrollArea)
        self.assertTrue(panel._scroll.widgetResizable())
        self.assertTrue(panel.checkbox("workspace:review").isChecked())
        self.assertTrue(panel.checkbox("user:global-one").isChecked())
        stopped = panel.checkbox("workspace:deploy")
        self.assertFalse(stopped.isEnabled())
        self.assertFalse(stopped.isChecked())
        self.assertIn("设置页已停用", stopped.text())
        self.assertIn("本会话可用 2 / 3", panel.summary_text())

        labels = [
            panel._content_layout.itemAt(i).widget().text()
            for i in range(panel._content_layout.count())
            if isinstance(panel._content_layout.itemAt(i).widget(), QLabel)
        ]
        self.assertIn("工作区 · 2", labels)
        self.assertIn("用户级 · 1", labels)

    def test_toggle_emits_exclusion_and_new_skill_defaults_available(self) -> None:
        registry = self._registry()
        panel = SkillPanel()
        panel.set_skills(registry.skills, registry.disabled)
        received: list[list[str]] = []
        panel.excluded_changed.connect(received.append)

        panel.checkbox("workspace:review").setChecked(False)
        self.assertEqual(received[-1], ["workspace:review"])
        self.assertEqual(panel.excluded(), {"workspace:review"})

        make_skill(self.workspace_skills, "zz-new")
        registry.refresh()
        panel.set_skills(registry.skills, registry.disabled)
        self.assertTrue(panel.checkbox("workspace:zz-new").isChecked())
        self.assertFalse(panel.checkbox("workspace:review").isChecked())
        self.assertEqual(panel.excluded(), {"workspace:review"})

        panel.checkbox("workspace:review").setChecked(True)
        self.assertEqual(panel.excluded(), set())
        self.assertEqual(received[-1], [])

    def test_set_excluded_restores_without_announcing(self) -> None:
        registry = self._registry()
        panel = SkillPanel()
        received: list[list[str]] = []
        panel.excluded_changed.connect(received.append)
        panel.set_skills(registry.skills, registry.disabled)

        panel.set_excluded({"workspace:review"})
        self.assertEqual(received, [])
        self.assertFalse(panel.checkbox("workspace:review").isChecked())
        panel.set_excluded(())
        self.assertTrue(panel.checkbox("workspace:review").isChecked())

    def test_disabled_checks_stay_disabled_after_rebuild(self) -> None:
        registry = self._registry(disabled={"workspace:deploy"})
        panel = SkillPanel()
        panel.set_skills(registry.skills, registry.disabled)
        panel.set_checks_enabled(False)
        self.assertFalse(panel.checkbox("workspace:review").isEnabled())

        # 目录重扫会重建勾选框，不能把「任务运行中」这道约束绕过去
        panel.set_skills(registry.skills, registry.disabled)
        self.assertFalse(panel.checkbox("workspace:review").isEnabled())

        panel.set_checks_enabled(True)
        self.assertTrue(panel.checkbox("workspace:review").isEnabled())
        self.assertFalse(panel.checkbox("workspace:deploy").isEnabled())

    def test_stale_and_disabled_exclusions_are_pruned(self) -> None:
        registry = self._registry()
        panel = SkillPanel()
        panel.set_skills(registry.skills, registry.disabled)
        panel.set_excluded({"workspace:review", "workspace:deploy", "user:missing"})

        registry.refresh(disabled={"workspace:review"})
        panel.set_skills(registry.skills, registry.disabled)
        self.assertEqual(panel.excluded(), {"workspace:deploy"})
        self.assertIn("已停用 1", panel.summary_text())


class RegistryAvailabilityTest(_SkillFixture, unittest.TestCase):
    def test_available_filters_catalog_tools_body_and_match(self) -> None:
        registry = self._registry()
        registry.set_session_excluded({"workspace:review"})

        self.assertEqual(names(registry.available), ["deploy", "global-one"])
        catalog = registry.catalog_text()
        self.assertIn("- `deploy`", catalog)
        self.assertNotIn("- `review`", catalog)

        tools = registry.build_tools()
        use = next(tool for tool in tools if tool.name == "use_skill")
        self.assertIn("不存在或已停用", use.func({"name": "review"}))
        self.assertIn("# Skill: deploy", use.func({"name": "deploy"}))

        body, chosen = registry.selected_text(["review", "deploy"])
        self.assertEqual([skill.name for skill in chosen], ["deploy"])
        self.assertNotIn("### Skill: review", body)
        self.assertEqual(registry.match("请做代码审查"), [])

    def test_clearing_exclusion_restores_previous_behaviour(self) -> None:
        registry = self._registry()
        registry.set_session_excluded({"workspace:review"})
        registry.set_session_excluded(())
        self.assertEqual(registry.available, registry.enabled)
        self.assertIn("- `review`", registry.catalog_text())
        self.assertEqual(registry.match("请做代码审查"), ["review"])

    def test_excluded_ids_reject_dirty_values(self) -> None:
        registry = self._registry()
        registry.set_session_excluded(["workspace:review", 3, None, "  "])
        self.assertEqual(registry.session_excluded, {"workspace:review"})


class MainWindowSessionSkillsTest(_SkillFixture, unittest.TestCase):
    def test_four_columns_and_toggle_action(self) -> None:
        window = self._window()
        try:
            # 左列 / 对话+输入 / 任务队列 / Skills：任务队列排在 Skills 左边
            self.assertEqual(window._body_splitter.count(), 4)
            self.assertIs(window._body_splitter.widget(0), window._left_splitter)
            self.assertIs(window._body_splitter.widget(2), window._task_queue)
            self.assertIs(window._body_splitter.widget(3), window._skill_panel)
            self.assertEqual(len(window._skill_panel._checks), 3)

            action = window._skills_panel_action
            self.assertTrue(action.isChecked())
            self.assertFalse(window._skill_panel.isHidden())
            action.trigger()
            self.assertTrue(window._skill_panel.isHidden())
            action.trigger()
            self.assertFalse(window._skill_panel.isHidden())
        finally:
            window.close()

    def test_toggle_updates_registry_menu_and_session_record(self) -> None:
        window = self._window()
        try:
            panel = window._skill_panel
            panel.checkbox("workspace:review").setChecked(False)
            self.assertEqual(window._skills.session_excluded, {"workspace:review"})
            self.assertEqual(
                window._session_excluded[window._active_session_id],
                {"workspace:review"},
            )
            self.assertEqual(names(window._skills.available), ["deploy", "global-one"])
            self.assertEqual(window._prompt_input._skill_picker._list.count(), 2)
            self.assertNotIn("- `review`", window._skills.catalog_text())

            panel.checkbox("workspace:review").setChecked(True)
            self.assertEqual(window._prompt_input._skill_picker._list.count(), 3)
            self.assertEqual(window._skills.available, window._skills.enabled)
        finally:
            window.close()

    def test_each_session_keeps_its_own_exclusions(self) -> None:
        window = self._window()
        try:
            first_id = window._active_session_id
            window._skill_panel.checkbox("workspace:review").setChecked(False)
            window._on_new_session()
            self.assertNotEqual(window._active_session_id, first_id)
            self.assertTrue(window._skill_panel.checkbox("workspace:review").isChecked())
            self.assertEqual(window._skills.session_excluded, set())

            window._skill_panel.checkbox("workspace:deploy").setChecked(False)
            window._on_session_activated(first_id)
            self.assertFalse(window._skill_panel.checkbox("workspace:review").isChecked())
            self.assertTrue(window._skill_panel.checkbox("workspace:deploy").isChecked())
            self.assertEqual(window._skills.session_excluded, {"workspace:review"})

            window._clear_history()
            self.assertTrue(window._skill_panel.checkbox("workspace:review").isChecked())
            self.assertNotIn(first_id, window._session_excluded)
        finally:
            window.close()

    def test_submit_uses_only_session_available_skills(self) -> None:
        window = self._window()
        try:
            window._skill_panel.checkbox("workspace:review").setChecked(False)
            captured: dict = {}

            class FakeRuntime:
                def __init__(self, *args, **kwargs) -> None:
                    captured["workspace"] = args[1]
                    captured["kwargs"] = kwargs

                def run(self, *args, **kwargs):
                    return []

                def cancel(self) -> None:
                    pass

                usage = None
                changes: list = []

            window._manager.build_model = lambda cfg, effort="": object()
            with patch("app.ui.main_window.AgentRuntime", FakeRuntime), patch(
                "app.ui.main_window.run_in_thread", return_value=_Handle()
            ):
                window._on_submit("请做代码审查")

            catalog = captured["kwargs"]["skill_catalog"]
            self.assertIn("- `deploy`", catalog)
            self.assertNotIn("- `review`", catalog)
            use = next(
                tool
                for tool in captured["workspace"].tools()
                if tool.name == "use_skill"
            )
            self.assertIn("不存在或已停用", use.func({"name": "review"}))
            self.assertFalse(window._skill_panel.checkbox("workspace:deploy").isEnabled())

            window._finish_task("就绪")
            self.assertTrue(window._skill_panel.checkbox("workspace:deploy").isEnabled())
        finally:
            window._active_handles.clear()
            window.close()

    def test_workspace_switch_and_settings_disable(self) -> None:
        window = self._window()
        try:
            window._skill_panel.checkbox("workspace:review").setChecked(False)
            other = self.base / "other-workspace"
            other.mkdir()
            window._apply_workspace(other)
            self.assertEqual(window._session_excluded, {})
            self.assertEqual(window._skills.session_excluded, set())
            self.assertEqual(len(window._skill_panel._checks), 1)  # 只剩用户级

            # 设置页停用后，面板列出但置灰，输入框菜单也不再给这一项
            self.settings.disabled_skills_json = dump_disabled({"user:global-one"})
            window._skills.refresh(
                disabled=parse_disabled(self.settings.disabled_skills_json)
            )
            window._sync_skills()
            stopped = window._skill_panel.checkbox("user:global-one")
            self.assertFalse(stopped.isEnabled())
            self.assertFalse(stopped.isChecked())
            self.assertEqual(window._prompt_input._skill_picker._list.count(), 0)
        finally:
            window.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
