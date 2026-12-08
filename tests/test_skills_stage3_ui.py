"""三期界面：设置页授权开关、审批卡与审批通道的「不再询问」双层禁用。

offscreen 运行，不需要显示器或模型：
.venv\\Scripts\\python.exe tests\\test_skills_stage3_ui.py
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

from app.agent import ApprovalDecision, ApprovalRequest
from app.config import Settings
from app.core import ProviderManager
from app.mcp import McpClientManager
from app.skills import SkillRegistry, parse_granted, workspace_skills_dir
from app.ui.agent_bridge import AgentBridge
from app.ui.dialogs.settings_dialog import SettingsDialog
from app.ui.dialogs.skills_page import SkillsPage
from app.ui.widgets.approval_panel import ApprovalPanel


def make_skill(
    base: Path,
    name: str,
    *,
    allowed: str = "",
    denied: str = "",
    script: bool = False,
) -> Path:
    directory = base / name
    directory.mkdir(parents=True, exist_ok=True)
    header = f"---\nname: {name}\ndescription: {name} 的说明\n"
    if allowed:
        header += f"allowed-tools: [{allowed}]\n"
    if denied:
        header += f"disallowed-tools: [{denied}]\n"
    header += "---"
    (directory / "SKILL.md").write_text(f"{header}\n\n按规范执行。\n", encoding="utf-8")
    if script:
        (directory / "scripts").mkdir(exist_ok=True)
        (directory / "scripts" / "build.py").write_text("print(1)\n", encoding="utf-8")
    return directory


class Stage3UiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.root = base / "workspace"
        self.root.mkdir()
        self.user = base / "user"
        make_skill(workspace_skills_dir(self.root), "writer", allowed="edit_file", denied="grep")
        make_skill(workspace_skills_dir(self.root), "builder", script=True)
        make_skill(workspace_skills_dir(self.root), "plain")
        qsettings = QSettings(str(base / "settings.ini"), QSettings.Format.IniFormat)
        self.settings = Settings(qsettings)
        self.settings.workspace_root = str(self.root)
        self.registry = SkillRegistry(self.root, user_dir=self.user / "skills")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _page(self) -> SkillsPage:
        return SkillsPage(self.settings, self.registry)

    def _dialog(self) -> SettingsDialog:
        return SettingsDialog(
            ProviderManager(self.settings),
            McpClientManager(),
            self.settings,
            registry=self.registry,
        )

    @staticmethod
    def _select(page: SkillsPage, name: str) -> None:
        for index in range(page._list.count()):
            item = page._list.item(index)
            if item.text().startswith(name + " "):
                page._list.setCurrentRow(index)
                return
        raise AssertionError(f"找不到 skill {name}")

    # ---- 设置页展示 ----
    def test_preview_shows_permission_fields_and_scripts(self) -> None:
        page = self._page()
        self._select(page, "writer")
        text = page._preview.toPlainText()
        self.assertIn("allowed-tools：edit_file", text)
        self.assertIn("disallowed-tools：grep", text)
        self._select(page, "builder")
        text = page._preview.toPlainText()
        self.assertIn("scripts/ 可执行脚本：scripts/build.py", text)
        self.assertIn("allowed-tools：（无）", text)
        page.close()

    def test_grant_checkbox_only_for_skills_declaring_allowed_tools(self) -> None:
        page = self._page()
        self._select(page, "writer")
        self.assertTrue(page._grant_check.isEnabled())
        self.assertFalse(page._grant_check.isChecked())  # 默认不信任
        self._select(page, "plain")
        self.assertFalse(page._grant_check.isEnabled())
        page.close()

    def test_grant_commit_persists_and_reloads(self) -> None:
        dialog = self._dialog()
        page = dialog._skills_page
        self.assertEqual(dialog._tabs.count(), 3)
        self.assertEqual(dialog._tabs.tabText(2), "Skills")
        self._select(page, "writer")
        page._grant_check.setChecked(True)
        # 切到另一个 skill 再切回来，勾选状态不能串、也不能丢
        self._select(page, "plain")
        self._select(page, "writer")
        self.assertTrue(page._grant_check.isChecked())
        self.assertEqual(page.commit(), "")
        self.assertEqual(parse_granted(self.settings.granted_skills_json), {"workspace:writer"})
        dialog.close()

        # 重新打开对话框应回显持久授权
        again = self._dialog()
        self._select(again._skills_page, "writer")
        self.assertTrue(again._skills_page._grant_check.isChecked())
        again.close()

    def test_grant_state_not_leaked_between_skills(self) -> None:
        page = self._page()
        self._select(page, "writer")
        page._grant_check.setChecked(True)
        self._select(page, "plain")
        page.commit()
        ids = parse_granted(self.settings.granted_skills_json)
        self.assertEqual(ids, {"workspace:writer"})
        self.assertNotIn("workspace:plain", ids)
        page.close()

    # ---- 审批卡 ----
    def _script_request(self, **kwargs) -> ApprovalRequest:  # noqa: ANN003
        return ApprovalRequest(
            tool="run_skill_script",
            args={"skill": "builder", "path": "scripts/build.py"},
            title="Skill: builder · scripts/build.py",
            detail="--- 脚本源码（build.py）---\nprint(1)",
            source_path=str(
                workspace_skills_dir(self.root) / "builder" / "scripts" / "build.py"
            ),
            allow_remember=kwargs.get("allow_remember", False),
        )

    def test_approval_panel_hides_remember_for_scripts(self) -> None:
        panel = ApprovalPanel()
        received: list[ApprovalDecision] = []
        panel.resolved.connect(lambda rid, decision: received.append(decision))
        panel.set_request(self._script_request())
        self.assertFalse(panel._remember.isVisible())
        self.assertFalse(panel._remember.isEnabled())
        self.assertIn("脚本绝对路径", panel._source_label.text())
        self.assertTrue(panel._source_label.isVisible())
        self.assertIn("脚本源码", panel._detail.toPlainText())
        self.assertIn("每次执行都要单独确认", panel._hint_label.text())
        panel._remember.setChecked(True)  # 即便被绕过勾选，也不应回传 remember
        panel._allow_button.click()
        self.assertEqual(len(received), 1)
        self.assertTrue(received[0].allowed)
        self.assertFalse(received[0].remember)
        panel.close()

    def test_approval_panel_keeps_remember_for_regular_tools(self) -> None:
        panel = ApprovalPanel()
        received: list[ApprovalDecision] = []
        panel.resolved.connect(lambda rid, decision: received.append(decision))
        panel.set_request(
            ApprovalRequest(
                tool="edit_file", args={}, title="edit_file", detail="x",
                allow_remember=True,
            )
        )
        self.assertTrue(panel._remember.isVisible())
        self.assertFalse(panel._source_label.isVisible())
        panel._remember.setChecked(True)
        panel._allow_button.click()
        self.assertTrue(received[0].remember)
        panel.close()

    # ---- 审批通道 ----
    def test_bridge_never_remembers_script_even_if_decision_says_so(self) -> None:
        bridge = AgentBridge()
        seen: list[str] = []
        bridge.approval_requested.connect(
            lambda req: (
                seen.append(req.request_id),
                bridge.resolve(
                    req.request_id,
                    ApprovalDecision(allowed=True, remember=True, reason="test"),
                ),
            )
        )
        first = bridge.request(self._script_request())
        self.assertTrue(first.allowed)
        self.assertEqual(bridge._remembered, set())
        second = bridge.request(self._script_request())
        self.assertTrue(second.allowed)
        self.assertEqual(len(seen), 2)  # 两次都真的弹了卡
        self.assertEqual(bridge._remembered, set())

    def test_bridge_still_remembers_regular_tools(self) -> None:
        bridge = AgentBridge()
        seen: list[str] = []
        bridge.approval_requested.connect(
            lambda req: (
                seen.append(req.request_id),
                bridge.resolve(
                    req.request_id,
                    ApprovalDecision(allowed=True, remember=True, reason="test"),
                ),
            )
        )
        req = ApprovalRequest(
            tool="edit_file", args={}, title="edit_file", detail="x", allow_remember=True
        )
        bridge.request(req)
        self.assertIn("edit_file", bridge._remembered)
        bridge.request(
            ApprovalRequest(tool="edit_file", args={}, title="edit_file", detail="y")
        )
        self.assertEqual(len(seen), 1)  # 第二次直接放行，没有再弹卡


if __name__ == "__main__":
    unittest.main(verbosity=2)
