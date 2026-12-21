"""右侧 Skills 面板：本会话可用 skill 的勾选清单。

``QScrollArea`` 里按「工作区 / 用户级」分组列出全部成功解析的 skill（包括
设置页停用的）。勾选 = 该 skill 在当前会话可用；取消后它既不进 system
清单，也不会出现在 use_skill / read_skill_file / run_skill_script 的工具表里。

状态用「排除集合」表示而不是「勾选集合」：默认空集合就是全部可用，目录里
后来新增的 skill 自动可用，不需要把旧勾选搬来搬去。停用项列出但置灰，
启停仍由设置页统一管理，避免两处状态互相覆盖。

组件只发信号、不碰 QSettings：是否按会话保存由主窗口决定。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QFrame,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.i18n import tr
from app.skills import Skill
from app.skills.loader import SCOPE_USER, SCOPE_WORKSPACE

_GROUPS = ((SCOPE_WORKSPACE, tr("ui.widgets.skill_panel.1")), (SCOPE_USER, tr("ui.widgets.skill_panel.2")))
_HINT = (
    tr("ui.widgets.skill_panel.3")
)
_MAX_DESCRIPTION = 56


def _clip(text: str) -> str:
    """窄栏里描述只占一行；完整内容放在 tooltip。"""
    value = " ".join(text.split())
    return value if len(value) <= _MAX_DESCRIPTION else value[:_MAX_DESCRIPTION].rstrip() + "…"


class SkillPanel(QWidget):
    """可滚动的 skill 勾选栏。"""

    # 用户改了勾选：发出本会话要排除的 skill_id 列表（已排序）
    excluded_changed = pyqtSignal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._skills: list[Skill] = []
        self._disabled: set[str] = set()
        self._excluded: set[str] = set()
        self._note = ""
        self._checks: dict[str, QCheckBox] = {}
        # 任务运行中置灰；重建列表时沿用，避免重扫目录绕过这道约束
        self._checks_enabled = True
        self._build_ui()
        self._rebuild()

    # ---- 构建 ----
    def _build_ui(self) -> None:
        title = QLabel(tr("ui.widgets.skill_panel.label.skills"))
        title.setProperty("role", "section")
        title.setToolTip(tr("ui.widgets.skill_panel.SkillPanel._build_ui.1"))

        self._summary = QLabel()
        self._summary.setProperty("role", "caption")
        self._summary.setWordWrap(True)
        self._summary.setText(_HINT)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self._content = QWidget()
        self._content_layout = QVBoxLayout(self._content)
        self._content_layout.setContentsMargins(0, 0, 0, 0)
        self._content_layout.setSpacing(2)
        self._scroll.setWidget(self._content)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(title)
        layout.addWidget(self._scroll, 1)
        layout.addWidget(self._summary)
        self.setMinimumWidth(180)

    # ---- 对外接口 ----
    def set_skills(
        self,
        skills: list[Skill],
        disabled: set[str] | None = None,
        note: str = "",
    ) -> None:
        """扫描结果或停用状态变化后重建；已消失或已停用的排除项自动丢弃。"""
        self._skills = list(skills)
        self._disabled = set(disabled or ())
        self._note = note.strip()
        self._rebuild()

    def set_excluded(self, ids: set[str] | list[str]) -> None:
        """恢复某个会话的选择；不发信号，避免把恢复当成一次用户操作。"""
        self._excluded = {item for item in ids if isinstance(item, str)}
        self._rebuild()

    def excluded(self) -> set[str]:
        return set(self._excluded)

    def checkbox(self, skill_id: str) -> QCheckBox | None:
        """按 skill_id 找勾选框，测试与调试用。"""
        return self._checks.get(skill_id)

    def summary_text(self) -> str:
        return self._summary.text()

    def set_checks_enabled(self, enabled: bool) -> None:
        """任务执行中禁止改勾选：本轮工具表已经绑定，改了要下一轮才生效。

        设置页停用的项无论何时都保持置灰。
        """
        self._checks_enabled = enabled
        for skill_id, box in self._checks.items():
            box.setEnabled(enabled and skill_id not in self._disabled)

    # ---- 内部 ----
    def _rebuild(self) -> None:
        valid = {
            skill.skill_id
            for skill in self._skills
            if skill.skill_id not in self._disabled
        }
        self._excluded.intersection_update(valid)

        self._checks.clear()
        while self._content_layout.count():
            item = self._content_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

        if not self._skills:
            empty = QLabel(tr("ui.widgets.skill_panel.SkillPanel._rebuild.1"))
            empty.setProperty("role", "caption")
            empty.setWordWrap(True)
            self._content_layout.addWidget(empty)
        else:
            for scope, label in _GROUPS:
                group = [s for s in self._skills if s.scope == scope]
                if not group:
                    continue
                heading = QLabel(f"{label} · {len(group)}")
                heading.setProperty("role", "caption")
                self._content_layout.addSpacing(4)
                self._content_layout.addWidget(heading)
                for skill in group:
                    self._content_layout.addWidget(self._make_row(skill))
        self._content_layout.addStretch(1)
        self._update_summary()

    def _make_row(self, skill: Skill) -> QWidget:
        row = QWidget()
        layout = QVBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        stopped = skill.skill_id in self._disabled
        box = QCheckBox(skill.name + (tr("ui.widgets.skill_panel.SkillPanel._make_row.1") if stopped else ""))
        box.setToolTip(
            f"{skill.name} · {skill.scope_label}\n{skill.description}\n"
            + (
                tr("ui.widgets.skill_panel.SkillPanel._make_row.2")
                if stopped
                else tr("ui.widgets.skill_panel.SkillPanel._make_row.3")
            )
        )
        box.setEnabled(self._checks_enabled and not stopped)
        box.setChecked(not stopped and skill.skill_id not in self._excluded)
        box.toggled.connect(
            lambda checked, skill_id=skill.skill_id: self._on_toggled(skill_id, checked)
        )
        self._checks[skill.skill_id] = box

        description = QLabel(_clip(skill.description))
        description.setProperty("role", "caption")
        description.setIndent(18)
        description.setEnabled(self._checks_enabled and not stopped)
        description.setToolTip(skill.description)

        layout.addWidget(box)
        layout.addWidget(description)
        layout.addSpacing(3)
        return row

    def _on_toggled(self, skill_id: str, checked: bool) -> None:
        if checked:
            self._excluded.discard(skill_id)
        else:
            self._excluded.add(skill_id)
        self._update_summary()
        self.excluded_changed.emit(sorted(self._excluded))

    def _update_summary(self) -> None:
        available = sum(
            1
            for skill in self._skills
            if skill.skill_id not in self._disabled
            and skill.skill_id not in self._excluded
        )
        lines = [
            tr("ui.widgets.skill_panel.SkillPanel._update_summary.1", available, len(self._skills), len(self._disabled), len(self._excluded)),
            _HINT,
        ]
        if self._note:
            lines.append(self._note)
        self._summary.setText("\n".join(lines))
