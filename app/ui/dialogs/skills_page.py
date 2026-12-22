"""设置里的 Skills 管理页。

列表里的勾选框控制启用/停用，改动在「完成」时统一落盘；「重新扫描」
只重读目录，不写配置。右侧是 SKILL.md 正文的只读预览——skill 放在
``.free-code-monkey/skills/`` 里，文件树与 grep 都看不到它，设置页是
用户唯一能直接检查内容的地方。
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt, QUrl, pyqtSlot
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.config import Settings
from app.i18n import tr
from app.skills import (
    SkillRegistry,
    dump_disabled,
    dump_granted,
    parse_disabled,
    parse_granted,
)
from app.ui.theme import set_state


class SkillsPage(QWidget):
    """skill 列表、启停、预览与错误诊断。"""

    def __init__(
        self,
        settings: Settings,
        registry: SkillRegistry,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._settings = settings
        self._registry = registry
        # 待落盘的授权状态，按 skill_id 记；默认全部不信任。
        self._granted: dict[str, bool] = {
            skill_id: True
            for skill_id in parse_granted(settings.granted_skills_json)
        }
        self._build_ui()
        self._connect_signals()
        self._load_list()

    # ---- 构建 ----
    def _build_ui(self) -> None:
        self._paths_label = QLabel()
        self._paths_label.setWordWrap(True)
        self._paths_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )

        self._list = QListWidget()
        self._list.setToolTip(tr("ui.dialogs.skills_page.SkillsPage._build_ui.1"))
        self._preview = QPlainTextEdit()
        self._preview.setReadOnly(True)
        self._preview.setPlaceholderText(tr("ui.dialogs.skills_page.SkillsPage._build_ui.2"))

        self._grant_check = QCheckBox(
            tr("ui.dialogs.skills_page.SkillsPage._build_ui.3")
        )
        self._grant_check.setToolTip(
            tr("ui.dialogs.skills_page.SkillsPage._build_ui.4")
        )
        self._grant_check.setEnabled(False)

        right = QVBoxLayout()
        right.addWidget(self._preview, 1)
        right.addWidget(self._grant_check)

        columns = QHBoxLayout()
        columns.addWidget(self._list, 1)
        columns.addLayout(right, 2)

        self._issues_label = QLabel()
        self._issues_label.setWordWrap(True)
        self._issues_label.hide()

        self._hint = QLabel("")
        self._hint.setWordWrap(True)

        self._rescan_button = QPushButton(tr("ui.dialogs.skills_page.SkillsPage._build_ui.5"))
        self._open_workspace_button = QPushButton(tr("ui.dialogs.skills_page.SkillsPage._build_ui.6"))
        self._open_user_button = QPushButton(tr("ui.dialogs.skills_page.SkillsPage._build_ui.7"))
        self._open_workspace_button.setToolTip(
            tr("ui.dialogs.skills_page.SkillsPage._build_ui.8")
        )
        self._auto_match = QCheckBox(tr("ui.dialogs.skills_page.SkillsPage._build_ui.9"))
        self._auto_match.setToolTip(
            tr("ui.dialogs.skills_page.SkillsPage._build_ui.10")
        )
        self._auto_match.setChecked(self._settings.skills_auto_match)
        buttons = QHBoxLayout()
        buttons.addWidget(self._rescan_button)
        buttons.addWidget(self._auto_match)
        buttons.addStretch(1)
        buttons.addWidget(self._open_workspace_button)
        buttons.addWidget(self._open_user_button)

        layout = QVBoxLayout(self)
        layout.addWidget(self._paths_label)
        layout.addLayout(columns, 1)
        layout.addWidget(self._issues_label)
        layout.addWidget(self._hint)
        layout.addLayout(buttons)

    def _connect_signals(self) -> None:
        self._list.currentItemChanged.connect(self._on_item_changed)
        self._grant_check.stateChanged.connect(self._on_grant_changed)
        self._rescan_button.clicked.connect(self._on_rescan)
        self._open_workspace_button.clicked.connect(self._on_open_workspace)
        self._open_user_button.clicked.connect(self._on_open_user)

    # ---- 列表 ----
    def _load_list(self) -> None:
        previous = self._list.currentRow()
        self._list.clear()
        for skill in self._registry.skills:
            item = QListWidgetItem(f"{skill.name}  [{skill.scope_label}]")
            item.setData(Qt.ItemDataRole.UserRole, skill.skill_id)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Unchecked
                if skill.skill_id in self._registry.disabled
                else Qt.CheckState.Checked
            )
            item.setToolTip(skill.description)
            self._list.addItem(item)

        enabled = len(self._registry.enabled)
        total = len(self._registry.skills)
        overridden = self._registry.overridden
        note = tr("ui.dialogs.skills_page.SkillsPage._load_list.1", tr("punctuation.list_sep").join(overridden)) if overridden else ""
        self._paths_label.setText(
            tr("ui.dialogs.skills_page.SkillsPage._load_list.2", self._registry.workspace_dir, self._registry.user_dir, total, enabled, note)
        )
        self._show_issues()
        if self._list.count() > 0:
            self._list.setCurrentRow(min(max(previous, 0), self._list.count() - 1))
        else:
            self._preview.clear()

    def _show_issues(self) -> None:
        issues = self._registry.issues
        if not issues:
            self._issues_label.clear()
            self._issues_label.hide()
            return
        lines = [f"• {issue.path.name}{tr('punctuation.colon')}{issue.reason}" for issue in issues[:8]]
        if len(issues) > 8:
            lines.append(tr("ui.dialogs.skills_page.SkillsPage._show_issues.1", len(issues) - 8))
        self._issues_label.setText(tr("ui.dialogs.skills_page.SkillsPage._show_issues.2") + "\n".join(lines))
        set_state(self._issues_label, "danger")
        self._issues_label.show()

    def _current_skill(self):
        item = self._list.currentItem()
        if item is None:
            return None
        skill_id = item.data(Qt.ItemDataRole.UserRole)
        return next((s for s in self._registry.skills if s.skill_id == skill_id), None)

    @pyqtSlot(QListWidgetItem, QListWidgetItem)
    def _on_item_changed(self, current: QListWidgetItem, previous: QListWidgetItem) -> None:
        skill = self._current_skill()
        if skill is None:
            self._preview.clear()
            self._grant_check.setEnabled(False)
            return
        triggers_line = tr("ui.dialogs.skills_page.SkillsPage._on_item_changed.1", skill.triggers) if skill.triggers else ""
        allowed = tr("punctuation.list_sep").join(skill.allowed_tools) or tr("ui.dialogs.skills_page.SkillsPage._on_item_changed.2")
        denied = tr("punctuation.list_sep").join(skill.disallowed_tools) or tr("ui.dialogs.skills_page.SkillsPage._on_item_changed.3")
        scripts = tr("punctuation.list_sep").join(skill.scripts) or tr("ui.dialogs.skills_page.SkillsPage._on_item_changed.4")
        self._preview.setPlainText(
            tr("ui.dialogs.skills_page.SkillsPage._on_item_changed.5", skill.name, skill.scope_label, skill.description, triggers_line, allowed, denied, scripts, skill.skill_file, skill.body)
        )
        # 切换选中项时只同步显示，不要反过来把勾选写进待落盘状态
        self._grant_check.blockSignals(True)
        self._grant_check.setChecked(self._granted.get(skill.skill_id, False))
        self._grant_check.setEnabled(bool(skill.allowed_tools))
        self._grant_check.blockSignals(False)

    @pyqtSlot(int)
    def _on_grant_changed(self, state: int) -> None:
        skill = self._current_skill()
        if skill is None:
            return
        self._granted[skill.skill_id] = bool(state)

    # ---- 操作 ----
    def _collect_disabled(self) -> set[str]:
        disabled: set[str] = set()
        for index in range(self._list.count()):
            item = self._list.item(index)
            if item.checkState() != Qt.CheckState.Checked:
                disabled.add(str(item.data(Qt.ItemDataRole.UserRole)))
        return disabled

    @pyqtSlot()
    def _on_rescan(self) -> None:
        # 不落盘：保留用户还没提交的勾选，只重读目录
        self._registry.refresh(disabled=self._collect_disabled())
        self._load_list()
        self._hint.setText(
            tr("ui.dialogs.skills_page.SkillsPage._on_rescan.1", len(self._registry.skills), len(self._registry.issues))
        )
        set_state(self._hint, "success")

    def reload(self) -> None:
        """目录热更新时刷新列表；保留当前选中行与尚未提交的启用勾选。"""
        pending: dict[str, Qt.CheckState] = {}
        for index in range(self._list.count()):
            item = self._list.item(index)
            pending[str(item.data(Qt.ItemDataRole.UserRole))] = item.checkState()
        self._load_list()
        for index in range(self._list.count()):
            item = self._list.item(index)
            state = pending.get(str(item.data(Qt.ItemDataRole.UserRole)))
            if state is not None:
                item.setCheckState(state)

    @pyqtSlot()
    def _on_open_workspace(self) -> None:
        self._open_dir(self._registry.workspace_dir)

    @pyqtSlot()
    def _on_open_user(self) -> None:
        self._open_dir(self._registry.user_dir)

    def _open_dir(self, path: Path) -> None:
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.show_error(tr("ui.dialogs.skills_page.SkillsPage._open_dir.1", exc))
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def show_error(self, message: str) -> None:
        self._hint.setText(message)
        set_state(self._hint, "danger")

    def commit(self) -> str:
        """「完成」时落盘。返回空串表示成功（与 MCP 页同一套约定）。"""
        disabled = self._collect_disabled()
        self._settings.disabled_skills_json = dump_disabled(disabled)
        self._settings.skills_auto_match = self._auto_match.isChecked()
        self._settings.granted_skills_json = dump_granted(
            {skill_id for skill_id, trusted in self._granted.items() if trusted}
        )
        self._registry.refresh(disabled=disabled)
        return ""


def registry_for(settings: Settings) -> SkillRegistry:
    """对话框没有被主窗口传入 registry 时的兜底（测试与独立使用）。"""
    root = Path(settings.workspace_root or Path.cwd())
    return SkillRegistry(
        root,
        disabled=parse_disabled(settings.disabled_skills_json),
    )
