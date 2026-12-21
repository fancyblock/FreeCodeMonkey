"""输入区里的审批卡片：就地确认一次工具调用。

以前用模态对话框：它会把整个窗口锁住，而任务本来就跑在后台线程里，界面
没必要停下来。卡片贴在输入框上方，出现时只代表「等你决定」，不点「允许执行」
就不会放行；默认焦点落在「拒绝」上，误按 Enter 也不会执行危险操作。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.agent import ApprovalDecision, ApprovalRequest
from app.i18n import tr
from app.ui.theme import mono_font

# 工具名对应一句话说明；tool 用运行时登记的名字，不是动作类别
_DANGER_HINT = {
    "edit_file": tr("ui.widgets.approval_panel.1"),
    "run_command": tr("ui.widgets.approval_panel.2"),
    "run_skill_script": (
        tr("ui.widgets.approval_panel.3")
    ),
}
_DEFAULT_HINT = tr("ui.widgets.approval_panel.4")


class ApprovalPanel(QFrame):
    """展示一次待确认的工具调用，把用户的选择发出去。"""

    resolved = pyqtSignal(str, object)  # request_id, ApprovalDecision
    height_changed = pyqtSignal()  # 展开 / 收起参数后卡片高度变了

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("approvalPanel")
        self._request: ApprovalRequest | None = None
        self._build_ui()
        self.hide()

    def _build_ui(self) -> None:
        title = QLabel(tr("ui.widgets.approval_panel.ApprovalPanel._build_ui.1"))
        title.setProperty("role", "title")

        self._tool_label = QLabel()
        self._tool_label.setProperty("role", "accent")
        self._tool_label.setWordWrap(True)
        self._tool_label.setFont(mono_font(10))

        header = QHBoxLayout()
        header.setSpacing(10)
        header.addWidget(title)
        header.addWidget(self._tool_label, 1)

        self._hint_label = QLabel()
        self._hint_label.setProperty("role", "danger")
        self._hint_label.setWordWrap(True)

        self._source_label = QLabel()
        self._source_label.setWordWrap(True)
        self._source_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self._source_label.hide()

        self._detail_toggle = QPushButton(tr("ui.widgets.approval_panel.ApprovalPanel._build_ui.2"))
        self._detail_toggle.setCheckable(True)
        self._detail_toggle.setToolTip(tr("ui.widgets.approval_panel.ApprovalPanel._build_ui.3"))
        self._detail_toggle.toggled.connect(self._on_toggle_detail)

        self._remember = QCheckBox()
        self._remember.setToolTip(tr("ui.widgets.approval_panel.ApprovalPanel._build_ui.4"))

        self._reject_button = QPushButton(tr("ui.widgets.approval_panel.ApprovalPanel._build_ui.5"))
        self._allow_button = QPushButton(tr("ui.widgets.approval_panel.ApprovalPanel._build_ui.6"))
        self._allow_button.setObjectName("danger")
        self._reject_button.clicked.connect(self._on_reject)
        self._allow_button.clicked.connect(self._on_allow)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        footer.addWidget(self._detail_toggle)
        footer.addSpacing(6)
        footer.addWidget(self._remember)
        footer.addStretch(1)
        footer.addWidget(self._reject_button)
        footer.addWidget(self._allow_button)

        self._detail = QPlainTextEdit()
        self._detail.setReadOnly(True)
        self._detail.setProperty("role", "code")
        self._detail.setFont(mono_font(9))
        self._detail.setMinimumHeight(80)
        self._detail.setMaximumHeight(150)
        self._detail.hide()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)
        layout.addLayout(header)
        layout.addWidget(self._hint_label)
        layout.addWidget(self._source_label)
        layout.addWidget(self._detail)
        layout.addLayout(footer)

    # ---- 对外 ----
    def set_request(self, request: ApprovalRequest) -> None:
        """铺开一次新请求；之前那张卡上的勾选与展开状态不带到下一次。"""
        self._request = request
        self._tool_label.setText(f"{request.tool} · {request.title}")
        self._hint_label.setText(_DANGER_HINT.get(request.tool, _DEFAULT_HINT))
        if request.source_path:
            self._source_label.setText(
                tr("ui.widgets.approval_panel.ApprovalPanel.set_request.1", request.source_path)
            )
            self._source_label.show()
        else:
            self._source_label.clear()
            self._source_label.hide()
        self._detail.setPlainText(request.detail)
        self._detail_toggle.setChecked(False)
        self._detail.hide()
        self._remember.setChecked(False)
        self._remember.setText(tr("ui.widgets.approval_panel.ApprovalPanel.set_request.2", request.tool))
        # 与 AgentBridge 的 allow_remember 检查构成双层：界面不给勾，通道也不记。
        # 隐藏之外再禁用，避免其它入口（键盘、程序化 setChecked）意外带上勾选。
        self._remember.setVisible(request.allow_remember)
        self._remember.setEnabled(request.allow_remember)
        self._remember.setToolTip(
            tr("ui.widgets.approval_panel.ApprovalPanel.set_request.3")
            if request.allow_remember
            else tr("ui.widgets.approval_panel.ApprovalPanel.set_request.4")
        )
        self.show()
        # 安全默认：焦点在「拒绝」上，误按 Enter 不会放行
        self._reject_button.setFocus(Qt.FocusReason.OtherFocusReason)

    def clear(self, request_id: str | None = None) -> None:
        """收起卡片；给了 request_id 时只在它仍是当前请求时才收。"""
        if request_id is not None and self.pending_request_id() != request_id:
            return
        self._request = None
        self._detail.clear()
        self._source_label.clear()
        self._source_label.hide()
        self.hide()

    def pending_request_id(self) -> str:
        """还等着裁决的请求 id；没有则为空串。"""
        if self._request is None:
            return ""
        return self._request.request_id

    def has_pending(self) -> bool:
        return self._request is not None

    # ---- 内部 ----
    def _on_toggle_detail(self, checked: bool) -> None:
        self._detail.setVisible(checked)
        self._detail_toggle.setText(tr("ui.widgets.approval_panel.ApprovalPanel._on_toggle_detail.1") if checked else tr("ui.widgets.approval_panel.ApprovalPanel._on_toggle_detail.2"))
        # 参数区很占地方：先让布局按新高度重算，再请主窗口给输入区让出位置
        self.updateGeometry()
        self.height_changed.emit()

    def _on_allow(self) -> None:
        request = self._request
        if request is None:
            return
        self._finish(
            request,
            ApprovalDecision(
                allowed=True,
                remember=request.allow_remember and self._remember.isChecked(),
                reason=tr("ui.widgets.approval_panel.ApprovalPanel._on_allow.1"),
            ),
        )

    def _on_reject(self) -> None:
        request = self._request
        if request is None:
            return
        self._finish(request, ApprovalDecision(allowed=False, reason=tr("ui.widgets.approval_panel.ApprovalPanel._on_reject.1")))

    def _finish(self, request: ApprovalRequest, decision: ApprovalDecision) -> None:
        # 先收起卡片再发信号：槽函数里可能马上推进到下一步
        self.clear()
        self.resolved.emit(request.request_id, decision)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape and self.has_pending():
            self._on_reject()
            return
        super().keyPressEvent(event)
