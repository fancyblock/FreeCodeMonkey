"""权限档位：默认弹卡确认 / 完全访问直接放行。

覆盖三层：配置持久化、输入区下拉的交互与样式、以及真跑一轮任务时
确认卡是否还会出现。
运行：.venv\\Scripts\\python.exe tests\\test_permission_mode.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langchain_core.messages import AIMessage
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication

from app.agent import ApprovalDecision, ApprovalRequest, AutoApprove
from app.config import Settings
from app.core import ProviderConfig, ProviderManager, ProviderStore
from app.ui import MainWindow
from app.ui.widgets.prompt_input import PromptInput
from store_support import workspace_store_factory
from test_agent_loop import ScriptedChatModel, tool_call


class AutoApproveTest(unittest.TestCase):
    def test_always_allows(self) -> None:
        request = ApprovalRequest(tool="edit_file", args={}, title="t", detail="d")
        self.assertTrue(AutoApprove().request(request).allowed)


class PromptInputTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_default_permission(self) -> None:
        widget = PromptInput()
        self.assertEqual(widget.permission(), "default")
        self.assertEqual(widget._permission_combo.currentData(), "default")
        self.assertFalse(widget._permission_combo.property("state"))

    def test_set_permission_marks_danger(self) -> None:
        widget = PromptInput()
        emitted: list[str] = []
        widget.permission_changed.connect(emitted.append)

        widget.set_permission("full")
        self.assertEqual(widget.permission(), "full")
        self.assertEqual(widget._permission_combo.currentData(), "full")
        # 完全访问必须常驻红色提醒；程序恢复档位不该触发用户操作信号
        self.assertEqual(widget._permission_combo.property("state"), "danger")
        self.assertEqual(emitted, [])

        widget.set_permission("default")
        self.assertEqual(widget._permission_combo.property("state"), "")

    def test_cancelled_confirmation_reverts(self) -> None:
        widget = PromptInput()
        emitted: list[str] = []
        widget.permission_changed.connect(emitted.append)
        widget._confirm_full_access = lambda: False  # 用户在确认框点了取消

        index = widget._permission_combo.findData("full")
        widget._permission_combo.setCurrentIndex(index)

        self.assertEqual(widget.permission(), "default")
        self.assertEqual(widget._permission_combo.currentData(), "default")
        self.assertEqual(emitted, [])

    def test_confirmed_switch_emits(self) -> None:
        widget = PromptInput()
        emitted: list[str] = []
        widget.permission_changed.connect(emitted.append)
        widget._confirm_full_access = lambda: True

        widget._permission_combo.setCurrentIndex(widget._permission_combo.findData("full"))

        self.assertEqual(widget.permission(), "full")
        self.assertEqual(emitted, ["full"])


class WindowTest(unittest.TestCase):
    """真跑一轮：完全访问下 edit_file 不该再摆出确认卡。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "hello.py").write_text('print("hello")\n', encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def build_window(self, model: ScriptedChatModel) -> MainWindow:
        settings = Settings(
            QSettings(str(self.root / "s.ini"), QSettings.Format.IniFormat)
        )
        settings.workspace_root = str(self.root)
        config = ProviderConfig(
            id="p1",
            type="openai_compatible",
            values={"name": "fake", "api_key": "sk-test", "model": "fake-model"},
        )
        settings.providers_json = ProviderStore.dumps([config])
        settings.active_provider_id = "p1"
        manager = ProviderManager(settings)
        manager.build_model = lambda cfg, effort="": model
        window = MainWindow(settings, manager, workspace_store_factory(self.root))
        window.show()
        return window

    def test_full_access_runs_without_approval_card(self) -> None:
        model = ScriptedChatModel(
            responses=[
                tool_call(
                    "edit_file",
                    {"path": "hello.py", "old_string": '"hello"', "new_string": '"hi"'},
                    "c1",
                ),
                AIMessage(content="已改好。"),
            ]
        )
        window = self.build_window(model)
        window._prompt_input.set_permission("full")
        window._on_submit("把 hello 改成 hi")

        asked = False
        deadline = time.monotonic() + 20.0
        while window._active_handles and time.monotonic() < deadline:
            self.app.processEvents()
            if window._prompt_input.has_pending_approval():
                asked = True
            time.sleep(0.01)
        self.app.processEvents()

        self.assertFalse(window._active_handles, "任务在超时前没有结束")
        self.assertFalse(asked, "完全访问下不该出现确认卡")
        self.assertEqual(
            (self.root / "hello.py").read_text(encoding="utf-8"), 'print("hi")\n'
        )
        self.assertIn("已改好", window._chat_view.toPlainText())
        window.close()

    def test_switch_does_not_persist(self) -> None:
        """完全访问不落盘：重启后必须回到默认权限。"""
        model = ScriptedChatModel(responses=[AIMessage(content="ok")])
        window = self.build_window(model)
        window._prompt_input.set_permission("full")
        self.assertEqual(window._prompt_input.permission(), "full")
        window.close()

        reopened = self.build_window(ScriptedChatModel(responses=[AIMessage(content="ok")]))
        self.assertEqual(reopened._prompt_input.permission(), "default")
        self.assertFalse(reopened._prompt_input._permission_combo.property("state"))
        reopened.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
