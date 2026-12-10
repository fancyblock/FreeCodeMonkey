"""对话区右侧的任务队列栏：待发送任务的排队、增删改与自动推进开关。

这个栏只负责「摆出来」和「把意图转成信号」：任务数据是会话的一部分
（``Session.queue`` / ``Session.queue_enabled``），存在会话文件里，什么时候
取队首、发送用什么参数、停止或出错后要不要接着跑，全部由主窗口决定。

两道约束写在组件里，因为它们必须挡住所有的入口：

- 启用状态下不许增删改：队列正在被自动消费，手改顺序或删条目会让「第几个
  任务在跑」变得难以解释。开关本身任何时候都能点，那是唯一能刹车的入口。
- 关闭状态下只是不推进，已经排进去的任务保持原样，不会因为关一次开关丢掉。

顶部的开关是一个可勾选按钮而不是复选框：它同时承担「状态显示」和「动作」两
个角色，启用时变成红色的「暂停队列」，一眼就能看出「现在正在跑、点一下就停」。
"""

from __future__ import annotations

from PyQt6.QtCore import QPoint, QSize, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.ui.icons import icon
from app.ui.sessions import QueuedTask

_TITLE_ROLE = Qt.ItemDataRole.UserRole + 1
_TEXT_ROLE = Qt.ItemDataRole.UserRole + 2
_TIP_ROLE = Qt.ItemDataRole.UserRole + 3

_HINT = "空闲时自动发送队首；增删改需先暂停队列。"
_DETAIL = (
    "队列跟着会话走：每个会话各有一份，切换会话就换成那一轮的任务。\n"
    "启用后本会话一空闲就发出队首任务并把它移出列表；停止或出错会自动暂停。\n"
    "任务按添加时的模式与权限快照发送，之后改输入框不会影响已排队的任务。"
)
_EMPTY_PLACEHOLDER = "（队列为空，在下方添加任务）"

# 添加区不需要很大的输入框：队列条目是任务描述，长文本回车换行即可
_EDITOR_HEIGHT = 64
# 列表行高：贴着字高会显得挤，也给双击/右键留出落点
_ROW_HEIGHT = 22


def _effort_text(effort: str) -> str:
    return {"low": "低", "medium": "中", "high": "高"}.get(effort, "")


def _task_suffix(task: QueuedTask) -> str:
    """队列条目的参数后缀：只标出会改变行为的两项。

    「完全访问」必须显性标出来——队列自动跑起来之后不会再弹确认卡，
    光看一条任务文本看不出这件事。
    """
    marks: list[str] = []
    if task.mode == "plan":
        marks.append("Plan")
    if task.permission == "full":
        marks.append("完全访问")
    effort = _effort_text(task.effort)
    if effort:
        marks.append(f"强度 {effort}")
    return " · ".join(marks)


def task_tooltip(task: QueuedTask) -> str:
    """悬停提示：全文 + 生效参数，栏窄时靠它看完整内容。"""
    lines = [" ".join(task.text.split())]
    detail = [
        "Plan 模式（只读）" if task.mode == "plan" else "Build 模式",
        "完全访问（不弹确认卡）" if task.permission == "full" else "默认权限",
    ]
    effort = _effort_text(task.effort)
    if effort:
        detail.append(f"推理强度 {effort}")
    lines.append("参数快照：" + " · ".join(detail))
    lines.append("自动发送时使用以上参数，不随输入框后续改动而变")
    return "\n".join(lines)


class TaskQueuePanel(QWidget):
    """可滚动的待发送任务列表 + 启用开关。"""

    # 用户点了「启用」复选框：主窗口据此写回会话并开始推进
    enabled_changed = pyqtSignal(bool)
    # 用户在底部输入区点了「添加」：新任务文本
    task_added = pyqtSignal(str)
    task_deleted = pyqtSignal(str)
    # (任务 id, 新文本)
    task_edited = pyqtSignal(str, str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tasks: list[QueuedTask] = []
        self._enabled = False
        # 启用状态下只读；重建列表时也按它恢复，避免重建绕过这道约束
        self._build_ui()
        self._rebuild()

    # ---- 构建 ----
    def _build_ui(self) -> None:
        title = QLabel("任务队列")
        title.setProperty("role", "section")
        title.setToolTip(_DETAIL)

        # 开关按钮：勾选态 = 队列在跑。文字与配色都由勾选态驱动（见 theme.QSS）
        self._toggle_button = QPushButton()
        self._toggle_button.setObjectName("queueToggle")
        self._toggle_button.setCheckable(True)
        self._toggle_button.toggled.connect(self._on_enabled_toggled)

        header = QVBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(4)
        header.addWidget(title)
        header.addWidget(self._toggle_button)

        self._list = QListWidget()
        self._list.setMinimumWidth(120)
        self._list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self._list.setWordWrap(False)
        self._list.setUniformItemSizes(True)
        self._list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._list.setToolTip("双击编辑，右键删除；启用状态下只读")
        self._list.itemDoubleClicked.connect(self._on_double_clicked)
        self._list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._list.customContextMenuRequested.connect(self._open_context_menu)

        self._editor = QPlainTextEdit()
        self._editor.setPlaceholderText("添加待执行任务…")
        self._editor.setFixedHeight(_EDITOR_HEIGHT)
        self._edit_button = QPushButton("添加到队列")
        self._edit_button.setIcon(icon("plus", size=14))
        self._edit_button.setToolTip("把这段描述排到队尾；参数按当前输入框的档位记录")
        # 不走 clicked 的 checked 参数：这里只想要一次无参调用
        self._edit_button.clicked.connect(lambda: self._submit_editor())

        self._summary = QLabel()
        self._summary.setProperty("role", "caption")
        self._summary.setWordWrap(True)
        self._summary.setToolTip(_DETAIL)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addLayout(header)
        layout.addWidget(self._list, 1)
        layout.addWidget(self._editor)
        layout.addWidget(self._edit_button)
        layout.addWidget(self._summary)
        self.setMinimumWidth(190)

    # ---- 对外接口 ----
    def set_tasks(self, tasks: list[QueuedTask], enabled: bool = False) -> None:
        """整表重建：切会话、增删改与推进之后都由主窗口调用。"""
        self._tasks = list(tasks)
        self._enabled = bool(enabled)
        self._rebuild()

    def set_enabled_state(self, enabled: bool) -> None:
        """只改启用状态（主窗口在暂停队列后回写），不发信号、不碰任务表。"""
        self._enabled = bool(enabled)
        self._apply_mode()

    def enabled(self) -> bool:
        return self._enabled

    def task_ids(self) -> list[str]:
        """当前顺序下的任务 id，测试与调试用。"""
        return [task.id for task in self._tasks]

    def item_text(self, index: int) -> str:
        item = self._list.item(index)
        return item.text() if item is not None else ""

    def item_count(self) -> int:
        return self._list.count()

    def summary_text(self) -> str:
        return self._summary.text()

    def add_task_text(self, text: str) -> None:
        """程序化添加（供测试与将来的批量导入直接用）：界面上等同于点按钮。"""
        self._submit_editor(text)

    def apply_edit(self, task_id: str, text: str) -> None:
        """确认一次编辑；文本没变或为空就当作取消。"""
        if self._enabled:
            return
        value = text.strip()
        current = next((task for task in self._tasks if task.id == task_id), None)
        if current is None or not value or value == current.text:
            return
        self.task_edited.emit(task_id, value)

    def delete_task(self, task_id: str) -> None:
        """删除一条；启用状态下拒绝，与右键菜单的置灰保持一致。"""
        if self._enabled or not any(task.id == task_id for task in self._tasks):
            return
        self.task_deleted.emit(task_id)

    # ---- 内部 ----
    def _on_enabled_toggled(self, checked: bool) -> None:
        self._enabled = checked
        self._apply_mode()
        self.enabled_changed.emit(checked)

    def _sync_toggle(self) -> None:
        """把启用状态同步到按钮上：勾选态、文案与提示语一起换。

        按钮本身是「程序同步」而不是用户操作，所以屏蔽信号，避免回灌成
        一次新的启用请求；颜色由 ``theme.QSS`` 里的 ``:checked`` 规则接管，
        控件这边不用手工刷样式。
        """
        self._toggle_button.blockSignals(True)
        self._toggle_button.setChecked(self._enabled)
        self._toggle_button.blockSignals(False)
        if self._enabled:
            self._toggle_button.setText("暂停队列")
            self._toggle_button.setToolTip(
                "队列正在自动推进：点一下暂停，剩余任务原样保留，不会丢"
            )
        else:
            self._toggle_button.setText("启用队列")
            self._toggle_button.setToolTip(
                "启用后，本会话空闲时自动发送队首任务；随时可以暂停，暂停不会丢任务"
            )

    def _apply_mode(self) -> None:
        """按启用状态切换可编辑性与开关外观：启用时列表与添加区整体只读。"""
        editable = not self._enabled
        self._editor.setEnabled(editable)
        self._edit_button.setEnabled(editable)
        self._list.setToolTip(
            "队列已启用：正在按顺序自动发送，先点「暂停队列」才能增删改"
            if self._enabled
            else "双击编辑，右键删除"
        )
        self._sync_toggle()
        self._update_summary()

    def _submit_editor(self, text: str | None = None) -> None:
        if self._enabled:
            return
        value = (self._editor.toPlainText() if text is None else text).strip()
        if not value:
            return
        if text is None:
            self._editor.clear()
        self.task_added.emit(value)

    def _find(self, task_id: str) -> QueuedTask | None:
        return next((task for task in self._tasks if task.id == task_id), None)

    def _on_double_clicked(self, item: QListWidgetItem) -> None:
        task_id = item.data(Qt.ItemDataRole.UserRole)
        if task_id:
            self._request_edit(str(task_id))

    def _request_edit(self, task_id: str) -> None:
        """双击一条任务：弹多行输入框改文本；启用状态下不响应。"""
        task = self._find(task_id)
        if task is None or self._enabled:
            return
        text, ok = QInputDialog.getMultiLineText(
            self, "编辑任务", "任务内容（参数快照保持不变）：", task.text
        )
        if ok:
            self.apply_edit(task_id, text)

    def _open_context_menu(self, pos: QPoint) -> None:
        item = self._list.itemAt(pos)
        if item is None:
            return
        task_id = item.data(Qt.ItemDataRole.UserRole)
        if not task_id:
            return
        menu = QMenu(self)
        edit_action = menu.addAction("编辑…")
        delete_action = menu.addAction("删除")
        # 只置灰、不禁用整个菜单：置灰本身就是「先暂停队列」的提示
        edit_action.setEnabled(not self._enabled)
        delete_action.setEnabled(not self._enabled)
        if self._enabled:
            hint = menu.addAction("队列已启用，先点「暂停队列」才能修改")
            hint.setEnabled(False)
            menu.insertAction(edit_action, hint)
            menu.insertSeparator(edit_action)
        chosen = menu.exec(self._list.viewport().mapToGlobal(pos))
        if chosen is edit_action:
            self._request_edit(str(task_id))
        elif chosen is delete_action:
            # 一条任务只是几行文字，删掉容易重建，不值得再弹一次确认
            self.delete_task(str(task_id))

    def _rebuild(self) -> None:
        self._list.blockSignals(True)
        try:
            self._list.clear()
            if not self._tasks:
                # 空栏也留一句话：否则只剩一片空白，看不出这里是「能加任务」的
                empty = QListWidgetItem(_EMPTY_PLACEHOLDER)
                empty.setFlags(Qt.ItemFlag.NoItemFlags)
                empty.setToolTip(_DETAIL)
                self._list.addItem(empty)
            for index, task in enumerate(self._tasks, start=1):
                label = f"{index}. {task.preview}"
                suffix = _task_suffix(task)
                if suffix:
                    label += f"  · {suffix}"
                item = QListWidgetItem(label)
                # 默认行高贴着字高，几条任务挤成一片；给一点留白更好点中
                item.setSizeHint(QSize(0, _ROW_HEIGHT))
                item.setData(Qt.ItemDataRole.UserRole, task.id)
                item.setData(_TEXT_ROLE, task.text)
                item.setData(_TIP_ROLE, task_tooltip(task))
                item.setToolTip(str(item.data(_TIP_ROLE)))
                if self._enabled and index == 1:
                    # 队首就是下一个要自动发送的：加粗让它一眼可见
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                self._list.addItem(item)
        finally:
            self._list.blockSignals(False)
        self._apply_mode()

    def _update_summary(self) -> None:
        if not self._tasks:
            head = "运行中 · 队列为空" if self._enabled else "已暂停 · 队列为空"
        elif self._enabled:
            head = f"运行中 · 剩 {len(self._tasks)} 个待执行"
        else:
            head = f"已暂停 · {len(self._tasks)} 个等待启用"
        self._summary.setText(head + "\n" + _HINT)
