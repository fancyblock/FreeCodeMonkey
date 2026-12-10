"""任务队列：面板约束、会话存储与自动推进。

offscreen 运行，不需要显示器，也不会真的调用模型（发送入口被替换成桩）：
.venv\\Scripts\\python.exe tests\\test_task_queue.py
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
from PyQt6.QtGui import QFont, QFontMetrics
from PyQt6.QtWidgets import QApplication

from app.config import Settings
from app.core import ProviderConfig, ProviderManager, ProviderStore
from app.ui import MainWindow
from app.ui.sessions import QueuedTask, Session
from app.ui.widgets.task_queue import (
    _HEAD_ROLE,
    _ROW_HEIGHT,
    TaskQueuePanel,
    _TaskCardDelegate,
    wrap_lines,
)
from store_support import workspace_store_factory


def _task(text: str, **kwargs) -> QueuedTask:
    return QueuedTask.create(text, **kwargs)


class TaskQueuePanelTest(unittest.TestCase):
    """面板自身：启用状态严格挡住增删改，且不因重建而失效。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_add_emits_and_clears_editor(self) -> None:
        panel = TaskQueuePanel()
        received: list[str] = []
        panel.task_added.connect(received.append)

        panel._editor.setPlainText("  写一个测试  ")
        panel._submit_editor()
        self.assertEqual(received, ["写一个测试"])
        self.assertEqual(panel._editor.toPlainText(), "")
        # 空输入不该产生一条空任务
        panel._submit_editor()
        self.assertEqual(received, ["写一个测试"])

    def test_enabled_blocks_add_edit_delete(self) -> None:
        panel = TaskQueuePanel()
        task = _task("第一个")
        panel.set_tasks([task])
        added: list[str] = []
        edited: list[tuple[str, str]] = []
        deleted: list[str] = []
        panel.task_added.connect(added.append)
        panel.task_edited.connect(lambda i, t: edited.append((i, t)))
        panel.task_deleted.connect(deleted.append)

        panel.set_enabled_state(True)
        self.assertFalse(panel._editor.isEnabled())
        self.assertFalse(panel._edit_button.isEnabled())

        panel.add_task_text("插队")
        panel.apply_edit(task.id, "改一下")
        panel.delete_task(task.id)
        self.assertEqual((added, edited, deleted), ([], [], []))

        # 重新灌数据（推进时会重建列表）也不能绕过这道约束
        panel.set_tasks([task], enabled=True)
        self.assertFalse(panel._editor.isEnabled())
        panel.delete_task(task.id)
        self.assertEqual(deleted, [])

    def test_disabled_allows_all_three_operations(self) -> None:
        panel = TaskQueuePanel()
        task = _task("第一个")
        panel.set_tasks([task])
        edited: list[tuple[str, str]] = []
        deleted: list[str] = []
        panel.task_edited.connect(lambda i, t: edited.append((i, t)))
        panel.task_deleted.connect(deleted.append)

        panel.apply_edit(task.id, "改后的任务")
        panel.delete_task(task.id)
        self.assertEqual(edited, [(task.id, "改后的任务")])
        self.assertEqual(deleted, [task.id])
        # 文本没变或为空都算取消
        panel.apply_edit(task.id, "  ")
        panel.apply_edit("missing", "随便")
        self.assertEqual(len(edited), 1)

    def test_set_tasks_does_not_echo_enabled_signal(self) -> None:
        panel = TaskQueuePanel()
        received: list[bool] = []
        panel.enabled_changed.connect(received.append)

        panel.set_tasks([_task("一")], enabled=True)
        self.assertTrue(panel.enabled())
        self.assertEqual(received, [])

        panel._toggle_button.setChecked(False)
        self.assertEqual(received, [False])

    def test_toggle_button_reflects_state_in_text(self) -> None:
        """开关是一个按钮：文案随状态换，配色交给 QSS 的 :checked 规则。"""
        panel = TaskQueuePanel()
        button = panel._toggle_button
        # QSS 靠 objectName 命中规则，改名字两态样式就一起失效
        self.assertEqual(button.objectName(), "queueToggle")
        self.assertTrue(button.isCheckable())
        self.assertEqual(button.text(), "启用队列")
        self.assertIn("自动发送队首", button.toolTip())

        button.click()
        self.assertTrue(panel.enabled())
        self.assertEqual(button.text(), "暂停队列")
        self.assertIn("原样保留", button.toolTip())
        self.assertIn("运行中", panel.summary_text())

        button.click()
        self.assertFalse(panel.enabled())
        self.assertEqual(button.text(), "启用队列")
        self.assertIn("已暂停", panel.summary_text())

    def test_rows_are_card_sized(self) -> None:
        """每条任务占三倍行高，并由自绘 delegate 画成卡片。"""
        panel = TaskQueuePanel()
        panel.set_tasks([_task("一"), _task("二")])
        self.assertIsInstance(panel._list.itemDelegate(), _TaskCardDelegate)
        self.assertEqual(panel._list.item(0).sizeHint().height(), _ROW_HEIGHT)
        self.assertEqual(_ROW_HEIGHT, 66)

    def test_head_highlight_follows_enabled_state(self) -> None:
        """队首边框只在运行中成立：暂停后不能还留着「下一个就是它」的暗示。"""
        panel = TaskQueuePanel()
        panel.set_tasks([_task("一"), _task("二")], enabled=True)
        self.assertTrue(panel._list.item(0).data(_HEAD_ROLE))
        self.assertFalse(panel._list.item(1).data(_HEAD_ROLE))

        panel.set_enabled_state(False)
        self.assertFalse(panel._list.item(0).data(_HEAD_ROLE))

    def test_wrap_lines_limits_rows_and_elides(self) -> None:
        metrics = QFontMetrics(QFont())
        lines = wrap_lines("很长的任务描述" * 20, metrics, 100, 2)
        self.assertEqual(len(lines), 2)
        self.assertIn("…", lines[1])
        # 空文本与不可用宽度都不该画出内容
        self.assertEqual(wrap_lines("  ", metrics, 100, 2), [])
        self.assertEqual(wrap_lines("有内容", metrics, 0, 2), [])

    def test_clear_requires_confirmation(self) -> None:
        """清空要过一次确认；取消就是什么都没发生。"""
        panel = TaskQueuePanel()
        panel.set_tasks([_task("一"), _task("二")])
        cleared: list[bool] = []
        panel.queue_cleared.connect(lambda: cleared.append(True))

        with patch.object(TaskQueuePanel, "_confirm_clear", return_value=False):
            panel._clear_button.click()
        self.assertEqual(cleared, [])

        with patch.object(TaskQueuePanel, "_confirm_clear", return_value=True):
            panel._clear_button.click()
        self.assertEqual(cleared, [True])

    def test_clear_button_disabled_when_running_or_empty(self) -> None:
        panel = TaskQueuePanel()
        self.assertFalse(panel._clear_button.isEnabled())

        panel.set_tasks([_task("一")])
        self.assertTrue(panel._clear_button.isEnabled())

        panel.set_enabled_state(True)
        self.assertFalse(panel._clear_button.isEnabled())
        # 置灰的按钮点不动，确认框也不该弹出来
        with patch.object(TaskQueuePanel, "_confirm_clear", return_value=True) as box:
            panel._clear_button.click()
            box.assert_not_called()

    def test_set_enabled_state_syncs_button_silently(self) -> None:
        """主窗口暂停队列时只回写状态，不能把按钮点成一次新的启用。"""
        panel = TaskQueuePanel()
        received: list[bool] = []
        panel.enabled_changed.connect(received.append)

        panel.set_enabled_state(True)
        self.assertTrue(panel._toggle_button.isChecked())
        self.assertEqual(panel._toggle_button.text(), "暂停队列")
        self.assertEqual(received, [])

    def test_item_shows_order_and_permission_snapshot(self) -> None:
        panel = TaskQueuePanel()
        panel.set_tasks(
            [
                _task("修复登录", mode="plan", permission="full", effort="high"),
                _task("补充文档"),
            ]
        )
        text = panel.item_text(0)
        self.assertTrue(text.startswith("1. 修复登录"))
        self.assertIn("Plan", text)
        self.assertIn("完全访问", text)
        self.assertTrue(panel.item_text(1).startswith("2. 补充文档"))
        self.assertIn("完全访问", panel._list.item(0).toolTip())
        self.assertIn("已暂停", panel.summary_text())
        self.assertEqual(panel._toggle_button.text(), "启用队列")
        self.assertFalse(panel._toggle_button.isChecked())


class QueuedTaskStoreTest(unittest.TestCase):
    """序列化：坏数据只丢自己那条，参数白名单挡住意外的完全访问。"""

    def test_bad_parameters_fall_back(self) -> None:
        task = QueuedTask.from_dict(
            {"id": "t1", "text": "跑一下", "mode": "yolo", "permission": "root",
             "effort": "max"}
        )
        self.assertIsNotNone(task)
        assert task is not None
        self.assertEqual(task.mode, "build")
        self.assertEqual(task.permission, "default")
        self.assertEqual(task.effort, "")

    def test_empty_text_is_dropped(self) -> None:
        self.assertIsNone(QueuedTask.from_dict({"text": "   "}))
        self.assertIsNone(QueuedTask.from_dict("不是字典"))

    def test_session_roundtrip_keeps_order(self) -> None:
        session = Session.create(workspace="C:/tmp/x")
        session.queue = [_task("一"), _task("二", mode="plan")]
        session.queue_enabled = True

        restored = Session.from_dict(session.to_dict())
        assert restored is not None
        self.assertEqual([task.text for task in restored.queue], ["一", "二"])
        self.assertEqual(restored.queue[1].mode, "plan")
        # 启用状态不跨启动继承：重开软件一律回到未启用
        self.assertFalse(restored.queue_enabled)


class _QueueFixture:
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.base = base
        self.root = base / "workspace"
        self.root.mkdir()
        self.settings = Settings(
            QSettings(str(base / "settings.ini"), QSettings.Format.IniFormat)
        )
        self.settings.workspace_root = str(self.root)
        self.settings.providers_json = ProviderStore.dumps(
            [
                ProviderConfig(
                    id="p1",
                    type="openai_compatible",
                    values={"name": "fake", "api_key": "sk-test", "model": "gpt-5"},
                )
            ]
        )
        self.settings.active_provider_id = "p1"
        self.store_factory = workspace_store_factory(base)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _window(self) -> MainWindow:
        # 别让窗口扫到真实用户目录里的 skill
        with patch(
            "app.ui.main_window.QStandardPaths.writableLocation",
            return_value=str(self.base / "user"),
        ):
            return MainWindow(
                self.settings, ProviderManager(self.settings), self.store_factory
            )


class QueueFlowTest(_QueueFixture, unittest.TestCase):
    """主窗口：快照、推进、失败保留、中断暂停、切会话隔离。"""

    def test_add_task_snapshots_input_settings(self) -> None:
        window = self._window()
        prompt = window._prompt_input
        combo = prompt._mode_combo
        combo.setCurrentIndex(combo.findData("plan"))
        prompt.set_permission("full")

        window._task_queue.add_task_text("分析登录流程")

        session = window._active_session()
        self.assertEqual(len(session.queue), 1)
        task = session.queue[0]
        self.assertEqual(task.text, "分析登录流程")
        self.assertEqual(task.mode, "plan")
        self.assertEqual(task.permission, "full")

        # 之后改输入框不影响已经排进队列的快照
        prompt.set_permission("default")
        combo.setCurrentIndex(combo.findData("build"))
        self.assertEqual(session.queue[0].permission, "full")
        self.assertEqual(session.queue[0].mode, "plan")

        # 落盘后另一扇窗口能读到
        sessions, _active = window._session_store.load()
        self.assertEqual(
            [t.text for s in sessions for t in s.queue], ["分析登录流程"]
        )
        window.close()

    def test_enable_sends_head_and_removes_it(self) -> None:
        window = self._window()
        window._active_session().queue = [
            _task("第一件事", mode="plan"),
            _task("第二件事"),
        ]
        window._sync_task_queue()

        with patch.object(MainWindow, "_start_task", return_value=True) as start:
            window._task_queue._toggle_button.setChecked(True)
            start.assert_called_once()
            self.assertEqual(start.call_args.args[0], "第一件事")
            self.assertEqual(start.call_args.kwargs["mode"], "plan")
            self.assertEqual(start.call_args.kwargs["permission"], "default")

        session = window._active_session()
        self.assertTrue(session.queue_enabled)
        self.assertEqual([t.text for t in session.queue], ["第二件事"])
        # 队列接管后手动发送被锁住
        self.assertTrue(window._prompt_input.queue_locked())
        window.close()

    def test_queue_does_not_clear_hand_typed_draft(self) -> None:
        """队列自动发送时不能顺手清掉输入框里还没发的草稿。"""
        window = self._window()
        # 手动发送照旧清空，避免同一条提示词留在框里等着被误发
        window._prompt_input._edit.setPlainText("第一条")
        with patch.object(MainWindow, "_start_task", return_value=True):
            window._on_submit("手动这条")
        self.assertEqual(window._prompt_input.to_plain_text(), "")

        window._active_session().queue = [_task("自动跑这个")]
        window._sync_task_queue()
        window._prompt_input._edit.setPlainText("我还在写的另一段")
        with patch.object(MainWindow, "_start_task", return_value=True):
            window._task_queue._toggle_button.setChecked(True)
        self.assertEqual(window._prompt_input.to_plain_text(), "我还在写的另一段")
        window.close()

    def test_enable_with_empty_queue_does_nothing(self) -> None:
        window = self._window()
        with patch.object(MainWindow, "_start_task", return_value=True) as start:
            window._task_queue._toggle_button.setChecked(True)
            start.assert_not_called()
        self.assertTrue(window._active_session().queue_enabled)
        window.close()

    def test_failed_start_keeps_task_at_head(self) -> None:
        """起不来（缺 provider 等）时任务不能丢：留在队首，补齐条件后可继续。"""
        window = self._window()
        window._active_session().queue = [_task("还会再跑")]
        window._sync_task_queue()
        # 撤掉 provider：下一轮起不来，任务必须留在队首而不是被静默丢掉
        window._manager.remove("p1")
        self.assertIsNone(window._manager.active_config)

        window._task_queue._toggle_button.setChecked(True)

        session = window._active_session()
        self.assertEqual([t.text for t in session.queue], ["还会再跑"])
        self.assertTrue(session.queue_enabled)
        # 起不来的原因要留在对话里，不能只是静默不动
        system_texts = [
            entry[1] for entry in window._chat_view.entries() if entry[0] == "sys"
        ]
        self.assertTrue(any("LLM Provider" in text for text in system_texts))
        window.close()

    def test_clear_queue_wipes_list_and_persists(self) -> None:
        """确认清空后：列表清光、按钮置灰、存储里也不再挂着这些任务。"""
        window = self._window()
        session = window._active_session()
        session.queue = [_task("一"), _task("二")]
        window._sync_task_queue()
        self.assertTrue(window._task_queue._clear_button.isEnabled())

        with patch.object(TaskQueuePanel, "_confirm_clear", return_value=True):
            window._task_queue._clear_button.click()

        self.assertEqual(session.queue, [])
        # 空队列只剩那句占位提示
        self.assertEqual(window._task_queue.item_count(), 1)
        self.assertFalse(window._task_queue._clear_button.isEnabled())
        sessions, _active = window._session_store.load()
        self.assertEqual([t for s in sessions for t in s.queue], [])
        window.close()

    def test_error_pauses_queue_and_keeps_remaining(self) -> None:
        window = self._window()
        session = window._active_session()
        session.queue = [_task("后面的任务")]
        session.queue_enabled = True
        window._sync_task_queue()

        window._on_run_failed("boom", None)

        self.assertFalse(session.queue_enabled)
        self.assertFalse(window._task_queue.enabled())
        self.assertFalse(window._prompt_input.queue_locked())
        self.assertEqual([t.text for t in session.queue], ["后面的任务"])
        self.assertIn("已暂停", window.statusBar().currentMessage())
        window.close()

    def test_switch_session_keeps_each_queue_separate(self) -> None:
        window = self._window()
        first = window._active_session()
        first.queue = [_task("A 的任务")]
        first.queue_enabled = True
        window._sync_task_queue()

        window._on_new_session()
        second = window._active_session()
        self.assertNotEqual(first.id, second.id)
        self.assertEqual(window._task_queue.task_ids(), [])
        self.assertFalse(window._prompt_input.queue_locked())

        # 回到 A：它的启用状态还在，空闲就先把队首发出去
        with patch.object(MainWindow, "_start_task", return_value=True) as start:
            window._on_session_activated(first.id)
            start.assert_called_once()
        self.assertEqual(first.queue, [])
        self.assertTrue(first.queue_enabled)
        self.assertTrue(window._prompt_input.queue_locked())
        # B 自己的队列与开关不受影响
        self.assertFalse(second.queue_enabled)
        self.assertEqual(second.queue, [])
        window.close()


if __name__ == "__main__":
    unittest.main()
