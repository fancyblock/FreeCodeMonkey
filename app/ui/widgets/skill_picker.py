"""输入区的 skill 选择器：按钮 + 勾选时不会收起的复选菜单。

这里只维护勾选状态：可用项由主窗口扫描后 ``set_skills()`` 灌入，任务提交时
再由主窗口取走。勾选在会话内持续有效，新建/切换会话时由主窗口 ``clear()``。

菜单用 ``QWidgetAction`` 包一个 ``QListWidget``，而不用 checkable ``QAction``：
后者每勾一项都会收起菜单，多选要反复点开，体验很差。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QWidget,
    QWidgetAction,
)

from app.i18n import tr
from app.skills import Skill


class SkillPicker(QPushButton):
    """按钮文字显示勾选数；菜单里是可多选的 skill 列表。"""

    selection_changed = pyqtSignal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._skills: list[Skill] = []
        self._selected: list[str] = []
        self._menu = QMenu(self)
        self._list = QListWidget(self._menu)
        self._list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._list.setMinimumWidth(260)
        self._list.setMaximumHeight(260)
        self._holder = QWidgetAction(self._menu)
        self._holder.setDefaultWidget(self._list)
        self._menu.addAction(self._holder)
        self.setMenu(self._menu)
        self._list.itemChanged.connect(self._on_item_changed)
        self._rebuild()

    # ---- 对外接口 ----
    def set_skills(self, skills: list[Skill]) -> None:
        """扫描后同步选项；已消失或已停用的勾选自动丢弃。"""
        self._skills = list(skills)
        available = {skill.name for skill in self._skills}
        self._selected = [name for name in self._selected if name in available]
        self._rebuild()

    def selected(self) -> list[str]:
        return list(self._selected)

    def select(self, names: list[str]) -> None:
        """追加预选（关键词自动匹配用）；已勾选项保持不变。"""
        available = {skill.name for skill in self._skills}
        for name in names:
            if name in available and name not in self._selected:
                self._selected.append(name)
        self._rebuild()

    def clear(self) -> None:
        if not self._selected:
            return
        self._selected.clear()
        self._rebuild()

    # ---- 内部 ----
    def _rebuild(self) -> None:
        self._list.blockSignals(True)
        self._list.clear()
        for skill in self._skills:
            item = QListWidgetItem(f"{skill.name}  [{skill.scope_label}]")
            item.setData(Qt.ItemDataRole.UserRole, skill.name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked
                if skill.name in self._selected
                else Qt.CheckState.Unchecked
            )
            item.setToolTip(skill.description)
            self._list.addItem(item)
        self._list.blockSignals(False)
        self.setVisible(bool(self._skills))
        self._update_label()

    def _update_label(self) -> None:
        count = len(self._selected)
        self.setText(f"Skills ({count})" if count else "Skills")
        names = tr("punctuation.list_sep").join(self._selected) if count else tr("ui.widgets.skill_picker.SkillPicker._update_label.1")
        self.setToolTip(
            tr("ui.widgets.skill_picker.SkillPicker._update_label.2", names)
        )

    def _on_item_changed(self, item: QListWidgetItem) -> None:
        name = str(item.data(Qt.ItemDataRole.UserRole))
        checked = item.checkState() == Qt.CheckState.Checked
        if checked and name not in self._selected:
            self._selected.append(name)
        elif not checked:
            self._selected = [n for n in self._selected if n != name]
        self._update_label()
        self.selection_changed.emit(self.selected())
