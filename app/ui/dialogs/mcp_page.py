"""设置里的 MCP Server 管理页。

与 Provider 页同一套交互：左侧列表、右侧表单、改动在「完成」时统一落盘。
区别是这里多一个「测试连接」：它会真的连一次、读一次工具清单，再把结果贴回来
——配置对不对，一眼就能看到。

表单按传输方式分两组字段：stdio 填启动命令与参数，http 只填端点地址。
两组互斥显示，避免把「地址」填进「命令」这种错误。
"""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSlot
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.config import Settings
from app.i18n import tr
from app.mcp import (
    DEFAULT_TIMEOUT_SECONDS,
    TRANSPORT_HTTP,
    TRANSPORT_STDIO,
    McpClientManager,
    McpServerConfig,
    McpServerStatus,
    McpServerStore,
    format_args,
    format_env,
    parse_args,
    parse_env,
)
from app.ui.theme import set_state
from app.workers import release_handle, run_in_thread


def probe_server(config: McpServerConfig) -> McpServerStatus:
    """在一个独立线程里连一次、读工具清单、立刻关闭。

    用临时 manager 而不是主窗口那个：测试连接不该影响正在使用的连接，
    也不该把半死不活的状态留在主 manager 里。
    """
    manager = McpClientManager()
    try:
        return manager.connect_all([config])[0]
    finally:
        manager.close_all()


class McpPage(QWidget):
    """MCP server 列表与表单。"""

    def __init__(
        self,
        settings: Settings,
        manager: McpClientManager,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._settings = settings
        self._manager = manager
        self._configs: list[McpServerConfig] = McpServerStore.loads(
            settings.mcp_servers_json
        )
        self._editing_id = ""
        self._active_handles: list = []
        self._build_ui()
        self._connect_signals()
        self._load_list()
        self._select_first()

    # ---- 构建 ----
    def _build_ui(self) -> None:
        self._list = QListWidget()
        self._add_button = QPushButton(tr("ui.dialogs.mcp_page.McpPage._build_ui.1"))
        self._delete_button = QPushButton(tr("ui.dialogs.mcp_page.McpPage._build_ui.2"))
        list_buttons = QHBoxLayout()
        list_buttons.addWidget(self._add_button)
        list_buttons.addWidget(self._delete_button)

        left = QVBoxLayout()
        left.addWidget(QLabel(tr("ui.dialogs.mcp_page.McpPage._build_ui.3")))
        left.addWidget(self._list)
        left.addLayout(list_buttons)

        self._name_edit = QLineEdit()
        self._name_edit.setPlaceholderText(tr("ui.dialogs.mcp_page.McpPage._build_ui.4"))
        self._transport_combo = QComboBox()
        self._transport_combo.addItem(tr("ui.dialogs.mcp_page.McpPage._build_ui.5"), TRANSPORT_STDIO)
        self._transport_combo.addItem(tr("ui.dialogs.mcp_page.McpPage._build_ui.6"), TRANSPORT_HTTP)
        self._transport_combo.setToolTip(
            tr("ui.dialogs.mcp_page.McpPage._build_ui.7")
        )
        self._url_edit = QLineEdit()
        self._url_edit.setPlaceholderText(tr("ui.dialogs.mcp_page.McpPage._build_ui.8"))
        self._url_edit.setToolTip(
            tr("ui.dialogs.mcp_page.McpPage._build_ui.9")
        )
        self._command_edit = QLineEdit()
        self._command_edit.setPlaceholderText(tr("ui.dialogs.mcp_page.McpPage._build_ui.10"))
        self._args_edit = QPlainTextEdit()
        self._args_edit.setPlaceholderText(tr("ui.dialogs.mcp_page.McpPage._build_ui.11"))
        self._args_edit.setFixedHeight(84)
        self._env_edit = QPlainTextEdit()
        self._env_edit.setPlaceholderText(tr("ui.dialogs.mcp_page.McpPage._build_ui.12"))
        self._env_edit.setFixedHeight(72)

        self._cwd_edit = QLineEdit()
        self._cwd_edit.setPlaceholderText(tr("ui.dialogs.mcp_page.McpPage._build_ui.13"))
        self._browse_button = QPushButton(tr("ui.dialogs.mcp_page.McpPage._build_ui.14"))
        cwd_row = QHBoxLayout()
        cwd_row.addWidget(self._cwd_edit, 1)
        cwd_row.addWidget(self._browse_button)
        cwd_widget = QWidget()
        cwd_widget.setLayout(cwd_row)

        self._auto_check = QCheckBox(tr("ui.dialogs.mcp_page.McpPage._build_ui.15"))
        self._auto_check.setToolTip(
            tr("ui.dialogs.mcp_page.McpPage._build_ui.16")
        )
        self._enabled_check = QCheckBox(tr("ui.dialogs.mcp_page.McpPage._build_ui.17"))
        self._timeout_spin = QSpinBox()
        self._timeout_spin.setRange(5, 3600)
        self._timeout_spin.setSuffix(tr("ui.dialogs.mcp_page.McpPage._build_ui.18"))
        self._timeout_spin.setValue(DEFAULT_TIMEOUT_SECONDS)

        form = QFormLayout()
        form.addRow(tr("ui.dialogs.mcp_page.McpPage._build_ui.19"), self._name_edit)
        form.addRow(tr("ui.dialogs.mcp_page.McpPage._build_ui.20"), self._transport_combo)
        form.addRow(tr("ui.dialogs.mcp_page.McpPage._build_ui.21"), self._command_edit)
        form.addRow(tr("ui.dialogs.mcp_page.McpPage._build_ui.22"), self._args_edit)
        form.addRow(tr("ui.dialogs.mcp_page.McpPage._build_ui.23"), self._env_edit)
        form.addRow(tr("ui.dialogs.mcp_page.McpPage._build_ui.24"), cwd_widget)
        form.addRow(tr("ui.dialogs.mcp_page.McpPage._build_ui.25"), self._url_edit)
        form.addRow("", self._enabled_check)
        form.addRow(tr("ui.dialogs.mcp_page.McpPage._build_ui.26"), self._auto_check)
        form.addRow(tr("ui.dialogs.mcp_page.McpPage._build_ui.27"), self._timeout_spin)
        self._form = form

        self._form_host = QWidget()
        self._form_host.setLayout(form)
        self._apply_transport()

        self._test_button = QPushButton(tr("ui.dialogs.mcp_page.McpPage._build_ui.28"))
        self._test_result = QLabel("")
        self._test_result.setWordWrap(True)
        test_row = QHBoxLayout()
        test_row.addWidget(self._test_button)
        test_row.addStretch(1)

        self._hint = QLabel(tr("ui.dialogs.mcp_page.McpPage._build_ui.29"))
        self._hint.setWordWrap(True)

        right = QVBoxLayout()
        right.addWidget(self._hint)
        right.addWidget(self._form_host)
        right.addLayout(test_row)
        right.addWidget(self._test_result)
        right.addStretch(1)

        columns = QHBoxLayout(self)
        columns.addLayout(left, 1)
        columns.addLayout(right, 2)

    # ---- 传输方式 ----
    def _apply_transport(self, _index: int = 0) -> None:
        """按当前传输方式显隐字段组。

        行号对应 _build_ui 里的 addRow 顺序：2-5 是 stdio 组，6 是地址。
        """
        is_http = self._transport_combo.currentData() == TRANSPORT_HTTP
        for row in (2, 3, 4, 5):
            self._form.setRowVisible(row, not is_http)
        self._form.setRowVisible(6, is_http)

    def _connect_signals(self) -> None:
        self._list.currentItemChanged.connect(self._on_item_changed)
        self._add_button.clicked.connect(self._on_add)
        self._delete_button.clicked.connect(self._on_delete)
        self._browse_button.clicked.connect(self._on_browse)
        self._test_button.clicked.connect(self._on_test)
        self._transport_combo.currentIndexChanged.connect(self._apply_transport)

    # ---- 列表与表单 ----
    def _load_list(self) -> None:
        current = self._editing_id
        self._list.blockSignals(True)
        self._list.clear()
        for config in self._configs:
            item = QListWidgetItem(self._item_text(config))
            item.setData(Qt.ItemDataRole.UserRole, config.id)
            self._list.addItem(item)
        self._list.blockSignals(False)
        if current:
            self._select(current)

    def _item_text(self, config: McpServerConfig) -> str:
        text = config.label
        if config.is_http:
            text += "  [HTTP]"
        if not config.enabled:
            text += tr("ui.dialogs.mcp_page.McpPage._item_text.1")
        status = self._manager.status(config.id)
        if status is not None and status.connected:
            text += tr("ui.dialogs.mcp_page.McpPage._item_text.2", len(status.tools))
        return text

    def _select(self, config_id: str) -> None:
        for row in range(self._list.count()):
            item = self._list.item(row)
            if item.data(Qt.ItemDataRole.UserRole) == config_id:
                self._list.setCurrentRow(row)
                return

    def _select_first(self) -> None:
        if self._list.count() > 0:
            self._list.setCurrentRow(0)
        else:
            self._clear_form()

    def _current(self) -> McpServerConfig | None:
        if not self._editing_id:
            return None
        return next((c for c in self._configs if c.id == self._editing_id), None)

    def _fill_form(self, config: McpServerConfig) -> None:
        self._name_edit.setText(config.name)
        index = self._transport_combo.findData(config.transport)
        self._transport_combo.setCurrentIndex(index if index >= 0 else 0)
        self._url_edit.setText(config.url)
        self._command_edit.setText(config.command)
        self._args_edit.setPlainText(format_args(config.args))
        self._env_edit.setPlainText(format_env(config.env))
        self._cwd_edit.setText(config.cwd)
        self._auto_check.setChecked(config.auto_approve)
        self._enabled_check.setChecked(config.enabled)
        self._timeout_spin.setValue(config.call_timeout)
        self._apply_transport()
        self._form_host.setEnabled(True)
        self._test_button.setEnabled(True)

    def _clear_form(self) -> None:
        self._editing_id = ""
        for widget in (
            self._name_edit,
            self._command_edit,
            self._cwd_edit,
            self._url_edit,
        ):
            widget.clear()
        self._transport_combo.setCurrentIndex(0)
        self._args_edit.clear()
        self._env_edit.clear()
        self._auto_check.setChecked(False)
        self._enabled_check.setChecked(True)
        self._timeout_spin.setValue(DEFAULT_TIMEOUT_SECONDS)
        self._apply_transport()
        self._form_host.setEnabled(False)
        self._test_button.setEnabled(False)
        self._hint.setText(tr("ui.dialogs.mcp_page.McpPage._clear_form.1"))
        self._show_result("", state="")

    def _commit_form(self) -> None:
        """把表单内容写回正在编辑的配置（不落盘）。"""
        config = self._current()
        if config is None:
            return
        config.name = self._name_edit.text().strip()
        config.transport = self._transport_combo.currentData() or TRANSPORT_STDIO
        config.url = self._url_edit.text().strip()
        config.command = self._command_edit.text().strip()
        config.args = parse_args(self._args_edit.toPlainText())
        config.env = parse_env(self._env_edit.toPlainText())
        config.cwd = self._cwd_edit.text().strip()
        config.auto_approve = self._auto_check.isChecked()
        config.enabled = self._enabled_check.isChecked()
        config.timeout = self._timeout_spin.value()

    # ---- 槽函数 ----
    @pyqtSlot(QListWidgetItem, QListWidgetItem)
    def _on_item_changed(self, current: QListWidgetItem, previous: QListWidgetItem) -> None:
        self._commit_form()
        if current is None:
            self._clear_form()
            return
        config_id = current.data(Qt.ItemDataRole.UserRole)
        config = next((c for c in self._configs if c.id == config_id), None)
        if config is None:
            self._clear_form()
            return
        self._editing_id = config.id
        self._fill_form(config)
        self._hint.setText(tr("ui.dialogs.mcp_page.McpPage._on_item_changed.1", config.label))
        self._show_result("", state="")

    def _on_add(self) -> None:
        self._commit_form()
        config = McpServerConfig.create(tr("ui.dialogs.mcp_page.McpPage._on_add.1"), "")
        self._configs.append(config)
        self._editing_id = config.id
        self._load_list()
        self._select(config.id)
        self._name_edit.setFocus()
        self._name_edit.selectAll()

    def _on_delete(self) -> None:
        config = self._current()
        if config is None:
            return
        self._configs = [c for c in self._configs if c.id != config.id]
        self._editing_id = ""
        self._load_list()
        self._select_first()

    def _on_browse(self) -> None:
        start = self._cwd_edit.text().strip()
        directory = QFileDialog.getExistingDirectory(self, tr("ui.dialogs.mcp_page.McpPage._on_browse.1"), start)
        if directory:
            self._cwd_edit.setText(directory)

    @pyqtSlot()
    def _on_test(self) -> None:
        self._commit_form()
        config = self._current()
        if config is None:
            return
        try:
            config.validate()
        except ValueError as exc:
            self._show_result(tr("ui.dialogs.mcp_page.McpPage._on_test.1", exc), state="danger")
            return

        self._test_button.setDisabled(True)
        self._show_result(tr("ui.dialogs.mcp_page.McpPage._on_test.2"), state="")
        handle = run_in_thread(probe_server, config)
        self._active_handles.append(handle)
        handle.worker.result.connect(lambda status: self._on_test_done(status, handle))
        handle.worker.failed.connect(lambda msg: self._on_test_failed(msg, handle))
        handle.thread.finished.connect(lambda: self._release(handle))

    def _on_test_done(self, status: McpServerStatus, handle) -> None:
        if status.connected:
            names = tr("punctuation.list_sep").join(tool.name for tool in status.tools[:6])
            more = "" if len(status.tools) <= 6 else tr("ui.dialogs.mcp_page.McpPage._on_test_done.1")
            self._show_result(
                tr("ui.dialogs.mcp_page.McpPage._on_test_done.2", len(status.tools), names, more),
                state="success",
            )
            self._refresh_current_item()
        else:
            self._show_result(tr("ui.dialogs.mcp_page.McpPage._on_test_done.3", status.error), state="danger")
        self._finish_test(handle)

    def _on_test_failed(self, message: str, handle) -> None:
        self._show_result(tr("ui.dialogs.mcp_page.McpPage._on_test_failed.1", message), state="danger")
        self._finish_test(handle)

    def _finish_test(self, handle) -> None:
        self._test_button.setDisabled(False)
        if handle in self._active_handles:
            self._active_handles.remove(handle)

    def _release(self, handle) -> None:
        if handle in self._active_handles:
            self._active_handles.remove(handle)
        release_handle(handle)

    def _refresh_current_item(self) -> None:
        """列表项上的工具数来自主 manager；测完刷新一下文字。"""
        row = self._list.currentRow()
        if row < 0:
            return
        item = self._list.item(row)
        config = self._current()
        if item is not None and config is not None:
            item.setText(self._item_text(config))

    def _show_result(self, text: str, state: str) -> None:
        self._test_result.setText(text)
        set_state(self._test_result, state)

    def show_error(self, text: str) -> None:
        """供对话框在保存失败时把原因显示出来。"""
        self._show_result(text, state="danger")

    # ---- 保存 ----
    def commit(self) -> str:
        """校验并落盘。返回空串表示成功，否则是给用户看的错误说明。"""
        self._commit_form()
        for config in self._configs:
            try:
                config.validate()
            except ValueError as exc:
                return str(exc)
        names = [config.name.strip().lower() for config in self._configs]
        if len(set(names)) != len(names):
            return tr("ui.dialogs.mcp_page.McpPage.commit.1")
        self._settings.mcp_servers_json = McpServerStore.dumps(self._configs)
        self._settings.sync()
        return ""
