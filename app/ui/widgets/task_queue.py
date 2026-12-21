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

from PyQt6.QtCore import QPoint, QRect, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont, QFontMetrics, QPainter, QPen
from PyQt6.QtWidgets import (
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from app.i18n import tr
from app.ui.icons import icon
from app.ui.sessions import QueuedTask
from app.ui.theme import palette

_TITLE_ROLE = Qt.ItemDataRole.UserRole + 1
_TEXT_ROLE = Qt.ItemDataRole.UserRole + 2
_TIP_ROLE = Qt.ItemDataRole.UserRole + 3
# 卡片绘制用的三个字段：队首（加粗+强调边框）、序号、参数后缀
_HEAD_ROLE = Qt.ItemDataRole.UserRole + 4
_ORDER_ROLE = Qt.ItemDataRole.UserRole + 5
_SUFFIX_ROLE = Qt.ItemDataRole.UserRole + 6

_HINT = tr("ui.widgets.task_queue.1")
_DETAIL = (
    tr("ui.widgets.task_queue.2")
)
_EMPTY_PLACEHOLDER = tr("ui.widgets.task_queue.3")

# 添加区输入框：任务描述常要写清上下文，留出足够行数再回车换行
_EDITOR_HEIGHT = 160
# 卡片高度：原单行文本 22px 的三倍，够放「两行描述 + 一行参数」
_ROW_HEIGHT = 66
# 卡片到格子边的留白：相邻卡片之间靠它露出缝隙
_CARD_GAP = 3
# 卡片内部留白与序号徽标尺寸
_CARD_PAD = 6
_BADGE_SIZE = 18


def _effort_text(effort: str) -> str:
    return {"low": tr("ui.widgets.task_queue._effort_text.1"), "medium": tr("ui.widgets.task_queue._effort_text.2"), "high": tr("ui.widgets.task_queue._effort_text.3")}.get(effort, "")


def _task_suffix(task: QueuedTask) -> str:
    """队列条目的参数后缀：只标出会改变行为的两项。

    「完全访问」必须显性标出来——队列自动跑起来之后不会再弹确认卡，
    光看一条任务文本看不出这件事。
    """
    marks: list[str] = []
    if task.mode == "plan":
        marks.append("Plan")
    if task.permission == "full":
        marks.append(tr("ui.widgets.task_queue._task_suffix.1"))
    effort = _effort_text(task.effort)
    if effort:
        marks.append(tr("ui.widgets.task_queue._task_suffix.2", effort))
    return " · ".join(marks)


def task_tooltip(task: QueuedTask) -> str:
    """悬停提示：全文 + 生效参数，栏窄时靠它看完整内容。"""
    lines = [" ".join(task.text.split())]
    detail = [
        tr("ui.widgets.task_queue.task_tooltip.1") if task.mode == "plan" else tr("ui.widgets.task_queue.task_tooltip.2"),
        tr("ui.widgets.task_queue.task_tooltip.3") if task.permission == "full" else tr("ui.widgets.task_queue.task_tooltip.4"),
    ]
    effort = _effort_text(task.effort)
    if effort:
        detail.append(tr("ui.widgets.task_queue.task_tooltip.5", effort))
    lines.append(tr("ui.widgets.task_queue.task_tooltip.6") + " · ".join(detail))
    lines.append(tr("ui.widgets.task_queue.task_tooltip.7"))
    return "\n".join(lines)


def wrap_lines(
    text: str, metrics: QFontMetrics, width: int, max_lines: int
) -> list[str]:
    """按像素宽折行，最多 ``max_lines`` 行，溢出的内容折进最后一行的省略号。

    任务描述多为中文，按字符折即可；但英文单词不该被劈成两半，所以找到了
    空格就回退到空格处断行。宽度极窄（放不下一个字）时也要返回内容，否则
    卡片会画出一片空白。
    """
    rest = " ".join(text.split())
    if not rest or width <= 0:
        return []
    lines: list[str] = []
    while rest and len(lines) < max_lines:
        if metrics.horizontalAdvance(rest) <= width:
            lines.append(rest)
            rest = ""
            break
        # 二分找出这一行最多能塞下多少个字符
        low, high = 1, len(rest)
        while low < high:
            mid = (low + high + 1) // 2
            if metrics.horizontalAdvance(rest[:mid]) <= width:
                low = mid
            else:
                high = mid - 1
        cut = low
        space = rest.rfind(" ", 0, cut + 1)
        if space > 0 and space >= cut // 2:
            cut = space
        lines.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    if rest and lines:
        lines[-1] = metrics.elidedText(
            f"{lines[-1]} {rest}".strip(), Qt.TextElideMode.ElideRight, width
        )
    return lines


class _TaskCardDelegate(QStyledItemDelegate):
    """把每条任务画成一张卡片：序号徽标 + 最多两行描述 + 参数行。

    不用 item 文本直接绘制，是因为 ``QListWidgetItem`` 只有一行、也不会换行，
    而卡片高度是三倍行高，不放满两行描述就浪费了。``item.text()`` 仍然填成
    「序号 + 描述 + 参数」的一行版本，供悬停提示、测试与无 delegate 时兜底。
    """

    def paint(
        self, painter: QPainter, option: QStyleOptionViewItem, index
    ) -> None:
        task_id = index.data(Qt.ItemDataRole.UserRole)
        if not task_id:
            # 空队列的占位项：画一个虚线空框，让「这里能放任务」看得出来
            self._paint_placeholder(painter, option, index)
            return

        pal = palette()
        head = bool(index.data(_HEAD_ROLE))
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)

        card = QRectF(option.rect.adjusted(_CARD_GAP, _CARD_GAP, -_CARD_GAP, -_CARD_GAP))
        if selected:
            background, border = pal.accent_soft, pal.accent
        elif hovered:
            background, border = pal.surface_alt, pal.border_strong
        else:
            # 队首靠边框强调，不用深色底：底色一变就和「选中」混淆了
            background, border = pal.surface, (pal.accent if head else pal.border)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setBrush(QBrush(QColor(background)))
        painter.setPen(QPen(QColor(border), 1))
        painter.drawRoundedRect(card.adjusted(0.5, 0.5, -0.5, -0.5), 6, 6)

        text_left = int(card.left() + _CARD_PAD + _BADGE_SIZE + 8)
        text_width = int(card.right() - _CARD_PAD - text_left)

        suffix = str(index.data(_SUFFIX_ROLE) or "")
        suffix_font = QFont(option.font)
        suffix_font.setPointSizeF(max(7.0, option.font.pointSizeF() - 1))
        suffix_metrics = QFontMetrics(suffix_font)
        suffix_height = suffix_metrics.height() if suffix else 0
        gap = 4 if suffix else 0

        body_font = QFont(option.font)
        body_font.setBold(head)
        metrics = QFontMetrics(body_font)
        line_height = metrics.height()
        body_area = card.height() - 2 * _CARD_PAD - suffix_height - gap
        rows = max(1, min(2, int(body_area) // line_height))
        lines = wrap_lines(str(index.data(_TEXT_ROLE) or ""), metrics, text_width, rows)

        # 内容不满一张卡片时整体居中：只有一行描述的任务不该贴着上边留一片空
        content_height = len(lines) * line_height + suffix_height + gap
        body_top = card.top() + _CARD_PAD + max(
            0.0, (card.height() - 2 * _CARD_PAD - content_height) / 2
        )

        # 序号徽标跟着第一行文字走，行数与字体变化时不会错位
        badge = QRectF(
            card.left() + _CARD_PAD,
            body_top + (line_height - _BADGE_SIZE) / 2,
            _BADGE_SIZE,
            _BADGE_SIZE,
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor(pal.surface_alt)))
        painter.drawRoundedRect(badge, 4, 4)
        order_font = QFont(option.font)
        order_font.setBold(True)
        order_font.setPointSizeF(max(7.0, option.font.pointSizeF() - 1))
        painter.setFont(order_font)
        painter.setPen(QPen(QColor(pal.accent if head else pal.text_muted)))
        painter.drawText(
            badge,
            int(Qt.AlignmentFlag.AlignCenter),
            str(index.data(_ORDER_ROLE) or ""),
        )

        painter.setFont(body_font)
        painter.setPen(QPen(QColor(pal.text)))
        for row, line in enumerate(lines):
            painter.drawText(
                QRect(
                    text_left,
                    int(body_top + row * line_height),
                    text_width,
                    line_height,
                ),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                line,
            )

        if suffix:
            painter.setFont(suffix_font)
            painter.setPen(QPen(QColor(pal.text_faint)))
            painter.drawText(
                QRectF(
                    text_left,
                    body_top + len(lines) * line_height + gap,
                    text_width,
                    suffix_height,
                ),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                suffix_metrics.elidedText(
                    suffix, Qt.TextElideMode.ElideRight, text_width
                ),
            )
        painter.restore()

    def _paint_placeholder(
        self, painter: QPainter, option: QStyleOptionViewItem, index
    ) -> None:
        pal = palette()
        card = QRectF(option.rect.adjusted(_CARD_GAP, _CARD_GAP, -_CARD_GAP, -_CARD_GAP))
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(QColor(pal.border), 1, Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(QBrush(QColor(pal.surface)))
        painter.drawRoundedRect(card.adjusted(0.5, 0.5, -0.5, -0.5), 6, 6)
        painter.setFont(option.font)
        painter.setPen(QPen(QColor(pal.text_faint)))
        painter.drawText(
            card,
            int(Qt.AlignmentFlag.AlignCenter),
            str(index.data(Qt.ItemDataRole.DisplayRole)),
        )
        painter.restore()


class TaskQueuePanel(QWidget):
    """可滚动的待发送任务列表 + 启用开关。"""

    # 用户点了「启用」按钮：主窗口据此写回会话并开始推进
    enabled_changed = pyqtSignal(bool)
    # 用户在确认框里点了「清空」：主窗口负责真正清掉本会话的队列
    queue_cleared = pyqtSignal()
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
        title = QLabel(tr("ui.widgets.task_queue.TaskQueuePanel._build_ui.1"))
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
        self._list.setMouseTracking(True)
        self._list.viewport().setMouseTracking(True)
        # 卡片全部自绘：圆角底、序号徽标、两行描述与参数行都在 delegate 里
        self._list.setItemDelegate(_TaskCardDelegate(self._list))
        self._list.setToolTip(tr("ui.widgets.task_queue.TaskQueuePanel._build_ui.2"))
        self._list.itemDoubleClicked.connect(self._on_double_clicked)
        self._list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._list.customContextMenuRequested.connect(self._open_context_menu)

        self._editor = QPlainTextEdit()
        self._editor.setPlaceholderText(tr("ui.widgets.task_queue.TaskQueuePanel._build_ui.3"))
        self._editor.setFixedHeight(_EDITOR_HEIGHT)
        self._edit_button = QPushButton(tr("ui.widgets.task_queue.TaskQueuePanel._build_ui.4"))
        self._edit_button.setIcon(icon("plus", size=14))
        self._edit_button.setToolTip(tr("ui.widgets.task_queue.TaskQueuePanel._build_ui.5"))
        # 不走 clicked 的 checked 参数：这里只想要一次无参调用
        self._edit_button.clicked.connect(lambda: self._submit_editor())

        # 清空是破坏性动作：红字描边放在最下面，点下去还要过一次确认
        self._clear_button = QPushButton(tr("ui.widgets.task_queue.TaskQueuePanel._build_ui.6"))
        self._clear_button.setObjectName("danger")
        self._clear_button.setToolTip(tr("ui.widgets.task_queue.TaskQueuePanel._build_ui.7"))
        self._clear_button.clicked.connect(self._on_clear_clicked)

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
        layout.addWidget(self._clear_button)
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

    def _on_clear_clicked(self) -> None:
        """清空全部待执行任务；先过确认框，取消就当作没点。"""
        if self._enabled or not self._tasks:
            return
        if not self._confirm_clear(len(self._tasks)):
            return
        self.queue_cleared.emit()

    def _confirm_clear(self, count: int) -> bool:
        """破坏性动作的确认：默认按钮是「取消」，误按一次回车不会清空队列。"""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(tr("ui.widgets.task_queue.TaskQueuePanel._confirm_clear.1"))
        box.setText(tr("ui.widgets.task_queue.TaskQueuePanel._confirm_clear.2", count))
        box.setInformativeText(
            tr("ui.widgets.task_queue.TaskQueuePanel._confirm_clear.3")
        )
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel
        )
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        yes = box.button(QMessageBox.StandardButton.Yes)
        if yes is not None:
            yes.setText(tr("ui.widgets.task_queue.TaskQueuePanel._confirm_clear.4"))
        cancel = box.button(QMessageBox.StandardButton.Cancel)
        if cancel is not None:
            cancel.setText(tr("ui.widgets.task_queue.TaskQueuePanel._confirm_clear.5"))
        return box.exec() == QMessageBox.StandardButton.Yes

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
            self._toggle_button.setText(tr("ui.widgets.task_queue.TaskQueuePanel._sync_toggle.1"))
            self._toggle_button.setToolTip(
                tr("ui.widgets.task_queue.TaskQueuePanel._sync_toggle.2")
            )
        else:
            self._toggle_button.setText(tr("ui.widgets.task_queue.TaskQueuePanel._sync_toggle.3"))
            self._toggle_button.setToolTip(
                tr("ui.widgets.task_queue.TaskQueuePanel._sync_toggle.4")
            )

    def _apply_mode(self) -> None:
        """按启用状态切换可编辑性与开关外观：启用时列表与添加区整体只读。"""
        editable = not self._enabled
        self._editor.setEnabled(editable)
        self._edit_button.setEnabled(editable)
        # 清空和增删改同一道约束：运行中不许动列表。空队列时也没什么可清
        self._clear_button.setEnabled(editable and bool(self._tasks))
        if self._enabled:
            self._clear_button.setToolTip(tr("ui.widgets.task_queue.TaskQueuePanel._apply_mode.1"))
        elif not self._tasks:
            self._clear_button.setToolTip(tr("ui.widgets.task_queue.TaskQueuePanel._apply_mode.2"))
        else:
            self._clear_button.setToolTip(
                tr("ui.widgets.task_queue.TaskQueuePanel._apply_mode.3", len(self._tasks))
            )
        self._list.setToolTip(
            tr("ui.widgets.task_queue.TaskQueuePanel._apply_mode.4")
            if self._enabled
            else tr("ui.widgets.task_queue.TaskQueuePanel._apply_mode.5")
        )
        self._refresh_head()
        self._sync_toggle()
        self._update_summary()

    def _refresh_head(self) -> None:
        """队首强调只在「运行中」成立：暂停后那条边框必须退回去。

        暂停走的是 ``set_enabled_state``，不会重建列表，所以只能在这里逐条改
        数据。改完请求一次重绘，卡片才会跟着变色。
        """
        for row in range(self._list.count()):
            item = self._list.item(row)
            if item.data(Qt.ItemDataRole.UserRole):
                item.setData(_HEAD_ROLE, self._enabled and row == 0)
        self._list.viewport().update()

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
            self, tr("ui.widgets.task_queue.TaskQueuePanel._request_edit.1"), tr("ui.widgets.task_queue.TaskQueuePanel._request_edit.2"), task.text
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
        edit_action = menu.addAction(tr("ui.widgets.task_queue.TaskQueuePanel._open_context_menu.1"))
        delete_action = menu.addAction(tr("ui.widgets.task_queue.TaskQueuePanel._open_context_menu.2"))
        # 只置灰、不禁用整个菜单：置灰本身就是「先暂停队列」的提示
        edit_action.setEnabled(not self._enabled)
        delete_action.setEnabled(not self._enabled)
        if self._enabled:
            hint = menu.addAction(tr("ui.widgets.task_queue.TaskQueuePanel._open_context_menu.3"))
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
                empty.setSizeHint(QSize(0, _ROW_HEIGHT))
                empty.setToolTip(_DETAIL)
                self._list.addItem(empty)
            for index, task in enumerate(self._tasks, start=1):
                label = f"{index}. {task.preview}"
                suffix = _task_suffix(task)
                if suffix:
                    label += f"  · {suffix}"
                item = QListWidgetItem(label)
                item.setSizeHint(QSize(0, _ROW_HEIGHT))
                item.setData(Qt.ItemDataRole.UserRole, task.id)
                item.setData(_TEXT_ROLE, task.text)
                item.setData(_TIP_ROLE, task_tooltip(task))
                item.setData(_ORDER_ROLE, index)
                item.setData(_SUFFIX_ROLE, suffix)
                item.setToolTip(str(item.data(_TIP_ROLE)))
                self._list.addItem(item)
        finally:
            self._list.blockSignals(False)
        self._apply_mode()

    def _update_summary(self) -> None:
        if not self._tasks:
            head = tr("ui.widgets.task_queue.TaskQueuePanel._update_summary.1") if self._enabled else tr("ui.widgets.task_queue.TaskQueuePanel._update_summary.2")
        elif self._enabled:
            head = tr("ui.widgets.task_queue.TaskQueuePanel._update_summary.3", len(self._tasks))
        else:
            head = tr("ui.widgets.task_queue.TaskQueuePanel._update_summary.4", len(self._tasks))
        self._summary.setText(head + "\n" + _HINT)
