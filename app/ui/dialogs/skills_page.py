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
from app.skills import SkillRegistry, dump_disabled, parse_disabled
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
        self._list.setToolTip("勾选=启用；同名时工作区级覆盖用户级")
        self._preview = QPlainTextEdit()
        self._preview.setReadOnly(True)
        self._preview.setPlaceholderText("选中左侧的 skill 查看 SKILL.md 正文")

        columns = QHBoxLayout()
        columns.addWidget(self._list, 1)
        columns.addWidget(self._preview, 2)

        self._issues_label = QLabel()
        self._issues_label.setWordWrap(True)
        self._issues_label.hide()

        self._hint = QLabel("")
        self._hint.setWordWrap(True)

        self._rescan_button = QPushButton("重新扫描")
        self._open_workspace_button = QPushButton("打开工作区目录")
        self._open_user_button = QPushButton("打开用户级目录")
        self._open_workspace_button.setToolTip(
            "目录不存在时会创建它，方便直接把 skill 包放进去（不会被 git 跟踪）。"
        )
        self._auto_match = QCheckBox("按关键词自动预选 skill")
        self._auto_match.setToolTip(
            "开启后：提交任务时若你没有手动勾选任何 skill，会按触发词与描述"
            "自动预选最多 2 个；预选结果可在输入框的 Skills 菜单里取消。"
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
        note = f"；工作区级已覆盖同名用户级：{'、'.join(overridden)}" if overridden else ""
        self._paths_label.setText(
            f"工作区：{self._registry.workspace_dir}\n"
            f"用户级：{self._registry.user_dir}\n"
            f"共 {total} 个 skill，{enabled} 个启用。同名以工作区级为准{note}。"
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
        lines = [f"• {issue.path.name}：{issue.reason}" for issue in issues[:8]]
        if len(issues) > 8:
            lines.append(f"…另有 {len(issues) - 8} 项")
        self._issues_label.setText("以下目录未能加载：\n" + "\n".join(lines))
        set_state(self._issues_label, "danger")
        self._issues_label.show()

    @pyqtSlot(QListWidgetItem, QListWidgetItem)
    def _on_item_changed(self, current: QListWidgetItem, previous: QListWidgetItem) -> None:
        if current is None:
            self._preview.clear()
            return
        skill_id = current.data(Qt.ItemDataRole.UserRole)
        skill = next((s for s in self._registry.skills if s.skill_id == skill_id), None)
        if skill is None:
            self._preview.clear()
            return
        triggers_line = f"触发词：{skill.triggers}\n" if skill.triggers else ""
        self._preview.setPlainText(
            f"# {skill.name}（{skill.scope_label}）\n"
            f"描述：{skill.description}\n"
            f"{triggers_line}"
            f"文件：{skill.skill_file}\n\n"
            f"{skill.body}"
        )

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
            f"已重新扫描：{len(self._registry.skills)} 个 skill，"
            f"{len(self._registry.issues)} 项未能加载。"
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
            self.show_error(f"无法创建目录：{exc}")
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
        self._registry.refresh(disabled=disabled)
        return ""


def registry_for(settings: Settings) -> SkillRegistry:
    """对话框没有被主窗口传入 registry 时的兜底（测试与独立使用）。"""
    root = Path(settings.workspace_root or Path.cwd())
    return SkillRegistry(
        root,
        disabled=parse_disabled(settings.disabled_skills_json),
    )
