"""输入区：确认卡 + Agent 模式下拉 + 权限下拉 + 多行文本输入 + 发送 / 停止按钮。"""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.agent import ApprovalRequest
from app.agent.usage import APPROXIMATE_MARK, compact_tokens
from app.core import EffortSupport
from app.constants import DEFAULT_CONTEXT_WINDOW
from app.i18n import tr
from app.skills import Skill
from app.ui.icons import icon
from app.ui.theme import context_level, palette, repolish, set_state
from app.ui.widgets.approval_panel import ApprovalPanel
from app.ui.widgets.skill_picker import SkillPicker

_MODE_OPTIONS = (
    ("plan", "Plan", tr("ui.widgets.prompt_input.1")),
    ("build", "Build", tr("ui.widgets.prompt_input.2")),
)
_DEFAULT_MODE = "build"

# 权限档位：默认会在危险操作前停下来问一次；完全访问直接放行，任务不再被打断。
# 与 mode 正交：Plan 模式本来就只读，档位对它没有实际影响。
_PERMISSION_OPTIONS = (
    ("default", tr("ui.widgets.prompt_input.3"), tr("ui.widgets.prompt_input.4")),
    ("full", tr("ui.widgets.prompt_input.5"), tr("ui.widgets.prompt_input.6")),
)
_DEFAULT_PERMISSION = "default"
_PERMISSION_HINT = tr("ui.widgets.prompt_input.7")

# 推理强度：空串表示不传参数，交给 provider 自己的默认值。
# 具体能选哪几档由当前模型的能力表决定，见 set_effort_support。
_EFFORT_OPTIONS = {
    "": (tr("ui.widgets.prompt_input.8"), tr("ui.widgets.prompt_input.9")),
    "low": (tr("ui.widgets.prompt_input.10"), tr("ui.widgets.prompt_input.11")),
    "medium": (tr("ui.widgets.prompt_input.12"), tr("ui.widgets.prompt_input.13")),
    "high": (tr("ui.widgets.prompt_input.14"), tr("ui.widgets.prompt_input.15")),
}
_DEFAULT_EFFORT = ""
_EFFORT_HINT = tr("ui.widgets.prompt_input.16")


def effort_text(effort: str) -> str:
    """推理强度的显示名。

    主窗口拿它给队列任务的参数快照拼状态栏文案：队列发送不经过输入框，
    读不到 ``effort_label()``。
    """
    return _EFFORT_OPTIONS.get(effort, (effort or tr("ui.widgets.prompt_input.effort_text.1"), ""))[0]

# 还没有任何一轮的用量时的占位，保持标签常驻，避免布局跳动
_TOKEN_PLACEHOLDER = "—"


class _PromptEdit(QPlainTextEdit):
    """支持 Ctrl+Enter 提交的文本编辑器。"""

    submit_shortcut = pyqtSignal()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Return and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.submit_shortcut.emit()
            return
        super().keyPressEvent(event)


class PromptInput(QWidget):
    """提示词输入组件。"""

    submitted = pyqtSignal(str)
    stop_requested = pyqtSignal()
    mode_changed = pyqtSignal(str)
    permission_changed = pyqtSignal(str)
    effort_changed = pyqtSignal(str)
    new_session_requested = pyqtSignal()
    approval_resolved = pyqtSignal(str, object)  # request_id, ApprovalDecision
    approval_size_changed = pyqtSignal()  # 卡片展开 / 收起参数后的高度变化

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._approval = ApprovalPanel()
        self._edit = _PromptEdit()
        self._mode_combo = QComboBox()
        self._permission_combo = QComboBox()
        self._skill_picker = SkillPicker()
        self._effort_label = QLabel(tr("ui.widgets.prompt_input.PromptInput.__init__.1"))
        self._effort_combo = QComboBox()
        self._context_bar = QProgressBar()
        self._token_label = QLabel()
        self._used_tokens = 0
        self._window_tokens = DEFAULT_CONTEXT_WINDOW
        # 权限档位以字段为准，下拉框只是它的投影（见 _on_permission_changed）
        self._permission = _DEFAULT_PERMISSION
        # 当前模型是否允许选推理强度；未拿到 provider 信息前整行先不显示
        self._effort_supported = False
        self._running = False
        # 任务队列启用中：手动发送整体锁住，由队列独占这个会话的推进权
        self._queue_locked = False
        self._send_button = QPushButton(tr("ui.widgets.prompt_input.PromptInput.__init__.2"))
        self._send_button.setObjectName("primary")
        self._send_button.setIcon(icon("send", palette().on_accent, 14))
        self._stop_button = QPushButton(tr("ui.widgets.prompt_input.PromptInput.__init__.3"))
        self._stop_button.setIcon(icon("stop", size=14))
        self._stop_button.setVisible(False)
        self._new_session_button = QPushButton(tr("ui.widgets.prompt_input.PromptInput.__init__.4"))
        self._new_session_button.setIcon(icon("plus", size=14))
        self._new_session_button.setToolTip(tr("ui.widgets.prompt_input.PromptInput.__init__.5"))
        self._build_ui()
        self._connect_signals()

    def _build_ui(self) -> None:
        self._edit.setPlaceholderText(tr("ui.widgets.prompt_input.PromptInput._build_ui.1"))
        self._edit.setMinimumHeight(80)

        self._mode_combo.setToolTip(tr("ui.widgets.prompt_input.PromptInput._build_ui.2"))
        for mode, label, tip in _MODE_OPTIONS:
            self._mode_combo.addItem(label, mode)
            self._mode_combo.setItemData(
                self._mode_combo.count() - 1,
                f"{label}{tr('punctuation.colon')}{tip}",
                Qt.ItemDataRole.ToolTipRole,
            )
        default_index = self._mode_combo.findData(_DEFAULT_MODE)
        if default_index >= 0:
            self._mode_combo.setCurrentIndex(default_index)

        self._permission_combo.setToolTip(_PERMISSION_HINT)
        for mode, label, tip in _PERMISSION_OPTIONS:
            self._permission_combo.addItem(label, mode)
            self._permission_combo.setItemData(
                self._permission_combo.count() - 1,
                f"{label}{tr('punctuation.colon')}{tip}",
                Qt.ItemDataRole.ToolTipRole,
            )
        self._select_permission(_DEFAULT_PERMISSION)
        self._apply_permission_style(_DEFAULT_PERMISSION)

        self._effort_combo.setToolTip(_EFFORT_HINT)
        self._fill_effort_options(("low", "medium", "high"))
        # 具体能不能选等 set_effort_support 拿到当前 provider 后再定
        self._effort_label.setVisible(False)
        self._effort_combo.setVisible(False)

        self._context_bar.setRange(0, 100)
        self._context_bar.setValue(0)
        self._context_bar.setFormat("%p%")
        self._context_bar.setTextVisible(True)
        self._context_bar.setFixedWidth(130)
        self._context_bar.setMaximumHeight(18)
        self._context_bar.setToolTip(tr("ui.widgets.prompt_input.PromptInput._build_ui.3"))

        # token 标签紧挨在进度条左边：先读「这次花了多少」，再看「窗口还剩多少」
        self._token_label.setProperty("role", "caption")
        self._update_token_label(0, 0, 0, 0, approximate=False)

        buttons = QHBoxLayout()
        buttons.addWidget(QLabel(tr("ui.widgets.prompt_input.label.agent")))
        buttons.addWidget(self._mode_combo)
        buttons.addWidget(self._permission_combo)
        buttons.addWidget(self._skill_picker)
        buttons.addWidget(self._effort_label)
        buttons.addWidget(self._effort_combo)
        buttons.addWidget(self._new_session_button)
        buttons.addStretch(1)
        buttons.addWidget(self._token_label)
        buttons.addWidget(self._context_bar)
        buttons.addWidget(self._stop_button)
        buttons.addWidget(self._send_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        # 确认卡贴在输入框正上方，出现时顶起输入区而不是盖住对话
        layout.addWidget(self._approval)
        layout.addWidget(self._edit)
        layout.addLayout(buttons)

    def _connect_signals(self) -> None:
        self._send_button.clicked.connect(self._emit_text)
        self._new_session_button.clicked.connect(self.new_session_requested.emit)
        self._stop_button.clicked.connect(self.stop_requested.emit)
        self._edit.submit_shortcut.connect(self._emit_text)
        self._mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        self._permission_combo.currentIndexChanged.connect(self._on_permission_changed)
        self._effort_combo.currentIndexChanged.connect(self._on_effort_changed)
        self._approval.resolved.connect(self.approval_resolved.emit)
        self._approval.height_changed.connect(self._on_approval_size_changed)

    def _on_approval_size_changed(self) -> None:
        self.updateGeometry()
        self.approval_size_changed.emit()

    def _on_mode_changed(self, index: int) -> None:
        mode = self._mode_combo.itemData(index)
        if mode:
            self.mode_changed.emit(str(mode))

    # ---- 权限档位 ----
    def _on_permission_changed(self, index: int) -> None:
        """用户切换权限：切到完全访问要先确认，取消则回退到原档位。

        以 ``self._permission`` 为准而不是读下拉框：信号发出时下拉框已经是新值，
        拿它当「上一档」会导致回退逻辑永远失效。
        """
        mode = str(self._permission_combo.itemData(index) or _DEFAULT_PERMISSION)
        if mode == "full" and self._permission != "full" and not self._confirm_full_access():
            self._select_permission(self._permission)
            self._apply_permission_style(self._permission)
            return
        self._permission = mode
        self._apply_permission_style(mode)
        self.permission_changed.emit(mode)

    def _confirm_full_access(self) -> bool:
        """一次性的风险确认：跳过弹窗后没有任何兜底，必须让用户明确点「开启」。"""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(tr("ui.widgets.prompt_input.PromptInput._confirm_full_access.1"))
        box.setText(tr("ui.widgets.prompt_input.PromptInput._confirm_full_access.2"))
        box.setInformativeText(
            tr("ui.widgets.prompt_input.PromptInput._confirm_full_access.3")
        )
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel
        )
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        yes = box.button(QMessageBox.StandardButton.Yes)
        if yes is not None:
            yes.setText(tr("ui.widgets.prompt_input.PromptInput._confirm_full_access.4"))
        cancel = box.button(QMessageBox.StandardButton.Cancel)
        if cancel is not None:
            cancel.setText(tr("ui.widgets.prompt_input.PromptInput._confirm_full_access.5"))
        return box.exec() == QMessageBox.StandardButton.Yes

    def _select_permission(self, mode: str) -> None:
        """按值选中档位；程序设置时不触发信号，避免初始化与回退被当成用户操作。"""
        index = self._permission_combo.findData(mode)
        if index < 0:
            return
        self._permission_combo.blockSignals(True)
        self._permission_combo.setCurrentIndex(index)
        self._permission_combo.blockSignals(False)

    def _apply_permission_style(self, mode: str) -> None:
        """完全访问时下拉框标红：任务跑起来就没有确认卡，界面上必须留个痕迹。"""
        set_state(self._permission_combo, "danger" if mode == "full" else "")

    def permission(self) -> str:
        """当前权限档位：default（弹卡确认）或 full（完全访问）。"""
        return self._permission

    def set_permission(self, mode: str) -> None:
        """按持久化配置恢复档位，不弹确认、不发信号。"""
        mode = "full" if mode == "full" else _DEFAULT_PERMISSION
        self._permission = mode
        self._select_permission(mode)
        self._apply_permission_style(mode)

    def _on_effort_changed(self, index: int) -> None:
        # 「默认」的值为空串，也要照常通知出去
        effort = self._effort_combo.itemData(index)
        self.effort_changed.emit(str(effort or ""))

    def _emit_text(self) -> None:
        text = self.to_plain_text()
        if text:
            self.submitted.emit(text)

    def to_plain_text(self) -> str:
        return self._edit.toPlainText().strip()

    def mode(self) -> str:
        """当前选中的 agent 模式：plan 或 build。"""
        data = self._mode_combo.currentData()
        return str(data) if data else _DEFAULT_MODE

    def effort(self) -> str:
        """当前选中的推理强度：low / medium / high，空串表示不指定。

        模型不支持时一律返回空串：界面上残留的旧选择不会被传给模型。
        """
        if not self._effort_supported:
            return _DEFAULT_EFFORT
        data = self._effort_combo.currentData()
        return str(data) if data else _DEFAULT_EFFORT

    def effort_label(self) -> str:
        """推理强度在下拉框里显示的文字（默认/低/中/高）。"""
        return self._effort_combo.currentText()

    # ---- 推理强度可用性 ----
    def set_effort_support(self, support: EffortSupport) -> None:
        """按当前 provider / 模型的真实能力更新这个选项。

        hidden 整行隐藏、off 显示但置灰并说明原因、on 给出真正可选的档位。
        """
        visible = support.mode != "hidden"
        self._effort_supported = support.mode == "on"
        self._effort_label.setVisible(visible)
        self._effort_combo.setVisible(visible)
        if visible:
            self._fill_effort_options(support.levels)
        self._effort_combo.setEnabled(
            self._effort_supported and not self._running and not self._queue_locked
        )
        self._effort_combo.setToolTip(
            _EFFORT_HINT if self._effort_supported else support.reason or _EFFORT_HINT
        )

    def effort_supported(self) -> bool:
        """当前模型是否允许选推理强度（测试与调试用）。"""
        return self._effort_supported

    def _fill_effort_options(self, levels: tuple[str, ...]) -> None:
        """重建选项：默认 + 模型声明的档位；旧选择不在了就回落到默认。"""
        previous = self._effort_combo.currentData()
        self._effort_combo.blockSignals(True)
        self._effort_combo.clear()
        for effort in ("", *levels):
            if effort not in _EFFORT_OPTIONS:
                # 核心层只会给低/中/高，这里挡一下外部构造的意外值
                continue
            label, tip = _EFFORT_OPTIONS[effort]
            self._effort_combo.addItem(label, effort)
            self._effort_combo.setItemData(
                self._effort_combo.count() - 1,
                tip,
                Qt.ItemDataRole.ToolTipRole,
            )
        index = self._effort_combo.findData(previous) if previous else -1
        self._effort_combo.setCurrentIndex(max(index, 0))
        self._effort_combo.blockSignals(False)

    # ---- 上下文占用 ----
    def set_context_usage(self, used_tokens: int, window_tokens: int) -> None:
        """更新进度条：已用 token 占模型上下文窗口的比例。"""
        self._used_tokens = max(0, int(used_tokens))
        self._window_tokens = max(1, int(window_tokens))
        percent = min(100, round(self._used_tokens * 100 / self._window_tokens))
        self._context_bar.setValue(percent)
        self._context_bar.setToolTip(
            tr("ui.widgets.prompt_input.PromptInput.set_context_usage.1", self._used_tokens, self._window_tokens, percent)
        )
        # 只切语义档位，颜色由全局 QSS 的 [level=...] 规则决定
        level = context_level(percent)
        if self._context_bar.property("level") != level:
            self._context_bar.setProperty("level", level)
            repolish(self._context_bar)

    def set_context_window(self, window_tokens: int) -> None:
        """模型换窗口时（例如切 provider）按新窗口重算比例。"""
        self.set_context_usage(self._used_tokens, window_tokens)

    def reset_context(self) -> None:
        self._used_tokens = 0
        self.set_context_usage(0, self._window_tokens)

    # ---- token 用量 ----
    def set_token_usage(
        self,
        input_tokens: int,
        output_tokens: int,
        *,
        session_in: int | None = None,
        session_out: int | None = None,
        approximate: bool = False,
    ) -> None:
        """更新进度条左边的 token 标签：显示这一轮，悬停看会话累计。

        ``session_in`` / ``session_out`` 不传时按「本轮即累计」处理。
        """
        self._update_token_label(
            max(0, int(input_tokens)),
            max(0, int(output_tokens)),
            max(0, int(input_tokens if session_in is None else session_in)),
            max(0, int(output_tokens if session_out is None else session_out)),
            approximate=approximate,
        )

    def token_label_text(self) -> str:
        """标签当前显示的内容，测试与调试用。"""
        return self._token_label.text()

    def _update_token_label(
        self,
        input_tokens: int,
        output_tokens: int,
        session_in: int,
        session_out: int,
        *,
        approximate: bool,
    ) -> None:
        if input_tokens or output_tokens:
            mark = APPROXIMATE_MARK if approximate else ""
            round_text = (
                f"↑ {mark}{compact_tokens(input_tokens)}  ↓ {mark}{compact_tokens(output_tokens)}"
            )
        else:
            round_text = f"↑ {_TOKEN_PLACEHOLDER}  ↓ {_TOKEN_PLACEHOLDER}"
        self._token_label.setText(round_text)

        hint = tr("ui.widgets.prompt_input.PromptInput._update_token_label.1", session_in, session_out)
        if input_tokens or output_tokens:
            hint = (
                tr("ui.widgets.prompt_input.PromptInput._update_token_label.2", input_tokens, output_tokens, input_tokens + output_tokens, hint)
            )
        if approximate:
            hint += tr("ui.widgets.prompt_input.PromptInput._update_token_label.3")
        self._token_label.setToolTip(hint)

    # ---- Skills ----
    def set_skills(self, skills: list[Skill]) -> None:
        """扫描结果变化时同步选择器；仍存在的勾选会保留。"""
        self._skill_picker.set_skills(skills)

    def selected_skills(self) -> list[str]:
        """本轮用户显式选定、要强制加载正文的 skill 名字。"""
        return self._skill_picker.selected()

    def preload_skills(self, names: list[str]) -> None:
        """关键词自动匹配命中时追加预选，用户可在菜单里取消。"""
        self._skill_picker.select(names)

    def clear_skill_selection(self) -> None:
        """新建/切换会话时清空：勾选只在会话内持续有效。"""
        self._skill_picker.clear()

    def clear(self) -> None:
        self._edit.clear()

    # ---- 审批卡 ----
    def show_approval(self, request: ApprovalRequest) -> None:
        """把一次待确认的工具调用放进输入区。"""
        self._approval.set_request(request)

    def clear_approval(self, request_id: str | None = None) -> None:
        """收起审批卡；给了 request_id 时只收对应的那张。"""
        self._approval.clear(request_id)

    def pending_request_id(self) -> str:
        return self._approval.pending_request_id()

    def has_pending_approval(self) -> bool:
        return self._approval.has_pending()

    def approval_height(self) -> int:
        """确认卡要多占的高度（含与输入框之间的间距）。"""
        return self._approval.sizeHint().height() + 6

    def set_running(self, running: bool) -> None:
        """任务进行中：禁用输入与发送，显示停止按钮。"""
        self._running = running
        self._apply_input_enabled()
        self._stop_button.setVisible(running)
        if not running:
            self._edit.setFocus()

    def set_queue_locked(self, locked: bool) -> None:
        """队列启用中：手动发送与参数选择整体禁用。

        只锁「发出一条新任务」这条路，停止按钮与确认卡照旧可用——队列跑
        起来之后更需要能立刻刹车。队列里的任务用的是各自记录的参数快照，
        与这里的下拉框无关，所以一起锁掉不会影响它们。
        """
        self._queue_locked = locked
        self._edit.setToolTip(
            tr("ui.widgets.prompt_input.PromptInput.set_queue_locked.1") if locked else ""
        )
        self._apply_input_enabled()

    def queue_locked(self) -> bool:
        return self._queue_locked

    def _apply_input_enabled(self) -> None:
        """输入区可编辑性 = 空闲 且 队列未接管；两个条件合一，互不覆盖。"""
        disabled = self._running or self._queue_locked
        self._edit.setDisabled(disabled)
        self._send_button.setDisabled(disabled)
        self._mode_combo.setDisabled(disabled)
        self._permission_combo.setDisabled(disabled)
        self._skill_picker.setDisabled(disabled)
        # 模型不支持推理强度时本来就该一直置灰，别被「任务结束」重新点亮
        self._effort_combo.setDisabled(disabled or not self._effort_supported)
        # 任务执行中或队列接管时不允许换会话，按钮同步置灰，避免点了没反应
        self._new_session_button.setDisabled(disabled)
