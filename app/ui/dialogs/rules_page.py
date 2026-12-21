"""设置里的项目规则管理页。

规则是工作区 ``.free-code-monkey/rules/`` 下的独立 Markdown 文件——与
``sessions.json`` 分开存放，互不影响。列表里的勾选框控制启用 / 停用，
改动在「完成」时统一落盘（只写 ``rules/disabled_json``，不改规则文件）；
右侧可直接新建、编辑、保存、删除规则文件，保存后下一轮任务生效。

启用中的规则会在每轮任务开始时作为「项目规则」段落注入 system prompt，
规则目录在文件树与 grep 里不可见（应用数据目录），这一页是用户检查与
维护规则内容的入口。
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt, QUrl, pyqtSlot
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.config import Settings
from app.rules import (
    RuleRegistry,
    create_rule,
    delete_rule,
    dump_disabled,
    parse_disabled,
    save_rule,
    validate_rule_name,
)
from app.ui.theme import set_state


class RulesPage(QWidget):
    """项目规则列表、启停、新建 / 编辑 / 删除、重扫与错误诊断。"""

    def __init__(
        self,
        settings: Settings,
        registry: RuleRegistry,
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
        self._list.setToolTip(
            "勾选=启用：启用中的规则每轮任务开始时作为「项目规则」注入 system prompt"
        )

        self._editor = QPlainTextEdit()
        self._editor.setPlaceholderText(
            "选中左侧的规则查看或编辑；修改后点「保存」。\n"
            "保存后下一轮任务生效，当前正在运行的轮次不受影响。"
        )

        self._issues_label = QLabel()
        self._issues_label.setWordWrap(True)
        self._issues_label.hide()

        self._hint = QLabel("")
        self._hint.setWordWrap(True)

        self._new_button = QPushButton("新建")
        self._new_button.setToolTip("在项目规则目录里新建一条规则（目录不存在会自动创建）")
        self._save_button = QPushButton("保存")
        self._save_button.setToolTip("把编辑器里的内容写回规则文件")
        self._delete_button = QPushButton("删除")
        self._delete_button.setToolTip("删除项目规则目录里的规则文件（会先确认）")
        self._rescan_button = QPushButton("重新扫描")
        self._open_dir_button = QPushButton("打开规则目录")
        self._open_dir_button.setToolTip(
            "目录不存在时会创建它，方便直接放 .md 规则文件（不会被 git 跟踪）。"
        )

        columns = QHBoxLayout()
        columns.addWidget(self._list, 1)
        columns.addWidget(self._editor, 2)

        buttons = QHBoxLayout()
        buttons.addWidget(self._new_button)
        buttons.addWidget(self._save_button)
        buttons.addWidget(self._delete_button)
        buttons.addWidget(self._rescan_button)
        buttons.addStretch(1)
        buttons.addWidget(self._open_dir_button)

        layout = QVBoxLayout(self)
        layout.addWidget(self._paths_label)
        layout.addLayout(columns, 1)
        layout.addWidget(self._issues_label)
        layout.addWidget(self._hint)
        layout.addLayout(buttons)

    def _connect_signals(self) -> None:
        self._list.currentItemChanged.connect(self._on_item_changed)
        self._new_button.clicked.connect(self._on_new)
        self._save_button.clicked.connect(self._on_save)
        self._delete_button.clicked.connect(self._on_delete)
        self._rescan_button.clicked.connect(self._on_rescan)
        self._open_dir_button.clicked.connect(self._on_open_dir)

    # ---- 列表 ----
    def _current_name(self) -> str:
        item = self._list.currentItem()
        return str(item.data(Qt.ItemDataRole.UserRole)) if item is not None else ""

    def _row_for(self, name: str) -> int:
        for index in range(self._list.count()):
            if str(self._list.item(index).data(Qt.ItemDataRole.UserRole)) == name:
                return index
        return -1

    def _pending_checks(self) -> dict[str, Qt.CheckState]:
        """列表里尚未提交的勾选状态（规则名 → 勾选态）。"""
        return {
            str(self._list.item(i).data(Qt.ItemDataRole.UserRole)): self._list.item(
                i
            ).checkState()
            for i in range(self._list.count())
        }

    def _collect_disabled(self) -> set[str]:
        return {
            str(self._list.item(i).data(Qt.ItemDataRole.UserRole))
            for i in range(self._list.count())
            if self._list.item(i).checkState() != Qt.CheckState.Checked
        }

    def _load_list(
        self,
        *,
        prefer: str = "",
        pending: dict[str, Qt.CheckState] | None = None,
        refresh_editor: bool = True,
    ) -> None:
        self._list.blockSignals(True)
        self._list.clear()
        for rule in self._registry.rules:
            label = rule.name + (f"  — {rule.description}" if rule.description else "")
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, rule.name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            state = pending.get(rule.name) if pending is not None else None
            if state is None:
                state = (
                    Qt.CheckState.Unchecked
                    if rule.name in self._registry.disabled
                    else Qt.CheckState.Checked
                )
            item.setCheckState(state)
            item.setToolTip(rule.description or rule.name)
            self._list.addItem(item)
        if self._list.count():
            row = self._row_for(prefer) if prefer else -1
            self._list.setCurrentRow(row if row >= 0 else 0)
        self._list.blockSignals(False)

        enabled = len(self._registry.enabled)
        total = len(self._registry.rules)
        self._paths_label.setText(
            f"项目规则目录：{self._registry.workspace_dir}\n"
            f"共 {total} 条规则，{enabled} 条启用；启用的规则在每轮任务开始时注入 system prompt。"
        )
        self._show_issues()
        if refresh_editor:
            if self._list.count():
                self._show_current()
            else:
                self._editor.clear()
                self._set_actions_enabled(False)

    def _show_issues(self) -> None:
        issues = self._registry.issues
        if not issues:
            self._issues_label.clear()
            self._issues_label.hide()
            return
        lines = [f"• {issue.path.name}：{issue.reason}" for issue in issues[:8]]
        if len(issues) > 8:
            lines.append(f"…另有 {len(issues) - 8} 项")
        self._issues_label.setText("以下规则文件未能加载：\n" + "\n".join(lines))
        set_state(self._issues_label, "danger")
        self._issues_label.show()

    def _set_actions_enabled(self, enabled: bool) -> None:
        self._editor.setEnabled(enabled)
        self._save_button.setEnabled(enabled)
        self._delete_button.setEnabled(enabled)

    def _show_current(self) -> None:
        """把当前选中规则的文件原文（含 frontmatter）读进编辑器。"""
        name = self._current_name()
        rule = next((r for r in self._registry.rules if r.name == name), None)
        if rule is None:
            self._editor.clear()
            self._set_actions_enabled(False)
            return
        try:
            text = rule.path.read_text(encoding="utf-8-sig")
        except OSError as exc:
            self._editor.clear()
            self.show_error(f"读取规则失败：{exc}")
            self._set_actions_enabled(False)
            return
        self._editor.setPlainText(text)
        self._editor.document().setModified(False)
        self._set_actions_enabled(True)

    @pyqtSlot(QListWidgetItem, QListWidgetItem)
    def _on_item_changed(self, current: QListWidgetItem, previous: QListWidgetItem) -> None:
        if current is None:
            self._editor.clear()
            self._set_actions_enabled(False)
            return
        self._show_current()

    # ---- 操作 ----
    def _after_change(self, prefer: str, message: str) -> None:
        pending = self._pending_checks()
        self._load_list(prefer=prefer, pending=pending)
        self._hint.setText(message)
        set_state(self._hint, "success")

    @pyqtSlot()
    def _on_new(self) -> None:
        name, ok = QInputDialog.getText(self, "新建规则", "规则名（文件名，不含 .md）：")
        if not ok:
            return
        try:
            clean = validate_rule_name(name)
        except ValueError as exc:
            self.show_error(f"无法新建规则：{exc}")
            return
        template = (
            f"# {clean}\n\n"
            "- 在这里写项目约定：编码规范、目录约定、验证方式等。\n"
        )
        try:
            path = create_rule(self._registry.workspace_dir, clean, template)
        except ValueError as exc:
            self.show_error(f"无法新建规则：{exc}")
            return
        self._registry.refresh()
        self._after_change(
            path.stem, f"已新建规则 {path.stem}；编辑内容后点「保存」写入文件。"
        )
        self._editor.setFocus()

    @pyqtSlot()
    def _on_save(self) -> None:
        name = self._current_name()
        if not name:
            return
        content = self._editor.toPlainText()
        try:
            save_rule(self._registry.workspace_dir, name, content)
        except ValueError as exc:
            self.show_error(f"保存失败：{exc}")
            return
        self._registry.refresh()
        self._after_change(name, f"已保存规则 {name}，下一轮任务生效。")

    @pyqtSlot()
    def _on_delete(self) -> None:
        name = self._current_name()
        if not name:
            return
        answer = QMessageBox.question(
            self,
            "删除规则",
            f"确定删除规则 {name}.md 吗？这会删掉项目规则目录里的规则文件。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            delete_rule(self._registry.workspace_dir, name)
        except ValueError as exc:
            self.show_error(f"删除失败：{exc}")
            return
        pending = self._pending_checks()
        pending.pop(name, None)
        self._registry.refresh()
        self._load_list(prefer="", pending=pending)
        self._hint.setText(f"已删除规则 {name}。")
        set_state(self._hint, "success")

    @pyqtSlot()
    def _on_rescan(self) -> None:
        # 不落盘：保留用户还没提交的勾选，只重读目录
        self._registry.refresh(disabled=self._collect_disabled())
        self._load_list(prefer=self._current_name())
        self._hint.setText(
            f"已重新扫描：{len(self._registry.rules)} 条规则，"
            f"{len(self._registry.issues)} 项未能加载。"
        )
        set_state(self._hint, "success")

    def reload(self) -> None:
        """规则目录外部变化时刷新列表。

        保留尚未提交的勾选与编辑器里未保存的改动：只要编辑器有未保存修改，
        重扫列表时就不覆盖编辑器内容。
        """
        pending = self._pending_checks()
        prefer = self._current_name()
        modified = self._editor.document().isModified()
        self._load_list(prefer=prefer, pending=pending, refresh_editor=not modified)
        if not self._list.count():
            self._editor.clear()
            self._set_actions_enabled(False)

    @pyqtSlot()
    def _on_open_dir(self) -> None:
        path = self._registry.workspace_dir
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
        """「完成」时落盘停用状态。返回空串表示成功（与 Skills / MCP 页同一约定）。"""
        disabled = self._collect_disabled()
        self._settings.disabled_rules_json = dump_disabled(disabled)
        self._registry.refresh(disabled=disabled)
        return ""


def rules_registry_for(settings: Settings) -> RuleRegistry:
    """对话框没有被主窗口传入规则注册表时的兜底（测试与独立使用）。"""
    root = Path(settings.workspace_root or Path.cwd())
    return RuleRegistry(root, disabled=parse_disabled(settings.disabled_rules_json))
