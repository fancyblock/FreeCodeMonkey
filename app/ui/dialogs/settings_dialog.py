"""设置对话框：管理 LLM Provider、MCP Server、Skills 与项目规则。

五个页签互不影响：Provider 页在「完成」时保存当前表单，
MCP 页在「完成」时整体校验并落盘，Skills 页在「完成」时保存启用状态，
规则页在「完成」时保存停用名单（规则文件本身由页内按钮即时读写）。
任一侧校验失败都不关闭窗口。
"""

from __future__ import annotations

from PyQt6.QtCore import QPoint, Qt, pyqtSlot
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.config import Settings
from app.constants import THEME_DARK, THEME_LIGHT, THEME_MODES, THEME_SYSTEM
from app.core import (
    ConnectionError,
    ProviderConfig,
    ProviderManager,
    PROVIDER_TYPES,
    get_spec,
    supports_model_list,
)
from app.i18n import tr
from app.mcp import McpClientManager
from app.rules import RuleRegistry
from app.skills import SkillRegistry
from app.ui.dialogs.mcp_page import McpPage
from app.ui.dialogs.rules_page import RulesPage, rules_registry_for
from app.ui.dialogs.skills_page import SkillsPage, registry_for
from app.ui.theme import apply_theme_mode, set_state
from app.workers import run_in_thread


class SettingsDialog(QDialog):
    """应用设置：LLM Provider 与 MCP Server。"""

    def __init__(
        self,
        manager: ProviderManager,
        mcp_manager: McpClientManager,
        settings: Settings,
        parent: QWidget | None = None,
        registry: SkillRegistry | None = None,
        initial_page: str = "",
        rules_registry: RuleRegistry | None = None,
    ) -> None:
        super().__init__(parent)
        self._manager = manager
        self._mcp_manager = mcp_manager
        self._settings = settings
        self._registry = registry or registry_for(settings)
        self._rules_registry = rules_registry or rules_registry_for(settings)
        self._initial_page = initial_page
        self._initial_theme_mode = settings.theme_mode
        self._field_edits: dict[str, QLineEdit] = {}
        self._fetch_button: QPushButton | None = None
        # 表单重建的代数：异步回调回来时若代数已变，说明用户换了配置，结果丢弃
        self._form_generation: int = 0
        self._editing_id: str = ""
        self._active_handles: list = []

        self.setWindowTitle(tr("ui.dialogs.settings_dialog.SettingsDialog.__init__.1"))
        self.setMinimumSize(780, 560)
        self._build_ui()
        self._connect_signals()
        self._load_list()
        self._select_first()

    # ---- 构建 ----
    def _build_ui(self) -> None:
        self._tabs = QTabWidget()
        self._tabs.addTab(self._build_provider_page(), tr("ui.dialogs.settings_dialog.tab.provider"))
        self._mcp_page = McpPage(self._settings, self._mcp_manager, self)
        self._tabs.addTab(self._mcp_page, tr("ui.dialogs.settings_dialog.tab.mcp"))
        self._skills_page = SkillsPage(self._settings, self._registry, self)
        self._tabs.addTab(self._skills_page, tr("ui.dialogs.settings_dialog.tab.skills"))
        self._rules_page = RulesPage(self._settings, self._rules_registry, self)
        self._tabs.addTab(self._rules_page, tr("ui.dialogs.settings_dialog.SettingsDialog._build_ui.1"))
        self._tabs.addTab(self._build_appearance_page(), tr("ui.dialogs.settings_dialog.SettingsDialog._build_ui.2"))
        # 顶栏的 MCP 下拉可以直接落到 MCP 页，省得自己再点一次页签
        index = {"provider": 0, "mcp": 1, "skills": 2, "rules": 3}.get(
            self._initial_page
        )
        if index:
            self._tabs.setCurrentIndex(index)

        self._done_button = QPushButton(tr("ui.dialogs.settings_dialog.SettingsDialog._build_ui.3"))
        self._done_button.clicked.connect(self.accept)

        layout = QVBoxLayout(self)
        layout.addWidget(self._tabs)
        layout.addWidget(self._done_button, alignment=Qt.AlignmentFlag.AlignRight)

    def _build_appearance_page(self) -> QWidget:
        """外观页：选主题模式，切换即预览，完成才落盘。"""
        labels = {
            THEME_LIGHT: tr("ui.dialogs.settings_dialog.SettingsDialog._build_appearance_page.1"),
            THEME_DARK: tr("ui.dialogs.settings_dialog.SettingsDialog._build_appearance_page.2"),
            THEME_SYSTEM: tr("ui.dialogs.settings_dialog.SettingsDialog._build_appearance_page.3"),
        }
        self._theme_combo = QComboBox()
        for mode in THEME_MODES:
            self._theme_combo.addItem(labels[mode], mode)
        index = self._theme_combo.findData(self._settings.theme_mode)
        self._theme_combo.setCurrentIndex(max(0, index))

        hint = QLabel(
            tr("ui.dialogs.settings_dialog.SettingsDialog._build_appearance_page.4")
        )
        hint.setWordWrap(True)
        form = QFormLayout()
        form.addRow(tr("ui.dialogs.settings_dialog.SettingsDialog._build_appearance_page.5"), self._theme_combo)

        page = QWidget()
        outer = QVBoxLayout(page)
        outer.addLayout(form)
        outer.addWidget(hint)
        outer.addStretch(1)
        return page

    def _build_provider_page(self) -> QWidget:
        # 左侧：已保存列表
        self._list = QListWidget()
        self._add_button = QPushButton(tr("ui.dialogs.settings_dialog.SettingsDialog._build_provider_page.1"))
        self._delete_button = QPushButton(tr("ui.dialogs.settings_dialog.SettingsDialog._build_provider_page.2"))
        list_buttons = QHBoxLayout()
        list_buttons.addWidget(self._add_button)
        list_buttons.addWidget(self._delete_button)

        left = QVBoxLayout()
        left.addWidget(QLabel(tr("ui.dialogs.settings_dialog.SettingsDialog._build_provider_page.3")))
        left.addWidget(self._list)
        left.addLayout(list_buttons)

        # 右侧：类型选择 + 动态表单
        self._type_combo = QComboBox()
        for key, spec in PROVIDER_TYPES.items():
            self._type_combo.addItem(spec.label, key)

        self._form_layout = QFormLayout()
        self._hint_label = QLabel(tr("ui.dialogs.settings_dialog.SettingsDialog._build_provider_page.4"))
        self._hint_label.setWordWrap(True)

        self._test_button = QPushButton(tr("ui.dialogs.settings_dialog.SettingsDialog._build_provider_page.5"))
        self._test_result = QLabel("")
        self._test_result.setWordWrap(True)

        right = QVBoxLayout()
        right.addWidget(QLabel(tr("ui.dialogs.settings_dialog.SettingsDialog._build_provider_page.6")))
        right.addWidget(self._type_combo)
        right.addLayout(self._form_layout)
        right.addWidget(self._test_button, alignment=Qt.AlignmentFlag.AlignLeft)
        right.addWidget(self._test_result)
        right.addStretch(1)

        columns = QHBoxLayout()
        columns.addLayout(left, 1)
        columns.addLayout(right, 2)

        page = QWidget()
        page.setLayout(columns)
        return page

    def _connect_signals(self) -> None:
        self._list.currentItemChanged.connect(self._on_item_changed)
        self._add_button.clicked.connect(self._on_add)
        self._delete_button.clicked.connect(self._on_delete)
        self._type_combo.currentIndexChanged.connect(self._on_type_changed)
        self._test_button.clicked.connect(self._on_test)
        self._theme_combo.currentIndexChanged.connect(self._on_theme_mode_changed)

    @pyqtSlot()
    def _on_theme_mode_changed(self) -> None:
        """切换时即时预览；是否保存由「完成」决定，「取消」会还原。"""
        app = QApplication.instance()
        if app is not None:
            apply_theme_mode(app, self._theme_combo.currentData())

    # ---- 列表与表单 ----
    def _load_list(self) -> None:
        self._list.clear()
        for config in self._manager.providers:
            item = QListWidgetItem(f"{config.name}  [{get_spec(config.type).label}]")
            item.setData(Qt.ItemDataRole.UserRole, config.id)
            self._list.addItem(item)

    def _select_first(self) -> None:
        if self._list.count() > 0:
            self._list.setCurrentRow(0)
        else:
            self._clear_form()

    def _build_form(self, type_key: str) -> None:
        """根据类型元数据重建表单控件。"""
        self._clear_form_widgets()
        spec = get_spec(type_key)
        for field in spec.fields:
            edit = QLineEdit()
            edit.setPlaceholderText(field.placeholder)
            edit.setText(field.default)
            if field.secret:
                edit.setEchoMode(QLineEdit.EchoMode.Password)
            self._field_edits[field.name] = edit
            label = field.label + (" *" if field.required else "")
            # 模型字段旁边挂一个「获取模型」按钮：按地址与 Key 问服务端要列表
            if field.name == "model" and supports_model_list(type_key):
                self._form_layout.addRow(label, self._build_model_row(edit))
            else:
                self._form_layout.addRow(label, edit)

    def _build_model_row(self, edit: QLineEdit) -> QWidget:
        """模型输入框 + 拉取按钮（输入框仍是 QLineEdit，便于统一取值）。"""
        button = QPushButton(tr("ui.dialogs.settings_dialog.SettingsDialog._build_model_row.1"))
        button.setToolTip(tr("ui.dialogs.settings_dialog.SettingsDialog._build_model_row.2"))
        button.clicked.connect(self._on_fetch_models)
        self._fetch_button = button

        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(edit, 1)
        layout.addWidget(button)
        return row

    def _clear_form_widgets(self) -> None:
        self._form_generation += 1
        self._fetch_button = None
        while self._form_layout.count():
            item = self._form_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._field_edits.clear()

    def _clear_form(self) -> None:
        self._clear_form_widgets()
        self._editing_id = ""
        self._hint_label.setText(tr("ui.dialogs.settings_dialog.SettingsDialog._clear_form.1"))
        self._test_result.setText("")

    def _set_form_values(self, config: ProviderConfig) -> None:
        for name, edit in self._field_edits.items():
            edit.setText(config.values.get(name, ""))

    def _collect_form_values(self) -> dict[str, str]:
        return {name: edit.text().strip() for name, edit in self._field_edits.items()}

    def _current_config(self) -> ProviderConfig | None:
        """用当前表单构造配置（不落盘）。"""
        type_key = self._type_combo.currentData()
        values = self._collect_form_values()
        if self._editing_id:
            return ProviderConfig(id=self._editing_id, type=type_key, values=values)
        return ProviderConfig.create(type_key, values)

    # ---- 槽函数 ----
    @pyqtSlot(QListWidgetItem, QListWidgetItem)
    def _on_item_changed(self, current: QListWidgetItem, previous: QListWidgetItem) -> None:
        # 切换前先把旧表单内容写回旧配置
        self._commit_form()
        if current is None:
            self._clear_form()
            return
        config_id = current.data(Qt.ItemDataRole.UserRole)
        config = self._manager.get(config_id)
        if config is None:
            return
        self._editing_id = config.id
        index = self._type_combo.findData(config.type)
        if index >= 0:
            self._type_combo.setCurrentIndex(index)
        self._build_form(config.type)
        self._set_form_values(config)
        self._type_combo.setEnabled(False)
        self._hint_label.setText(tr("ui.dialogs.settings_dialog.SettingsDialog._on_item_changed.1", config.name))
        self._test_result.setText("")

    def _on_type_changed(self) -> None:
        if not self._editing_id:
            self._build_form(self._type_combo.currentData())

    def _on_add(self) -> None:
        self._commit_form()
        # 新建时默认使用当前下拉框选中的类型
        type_key = self._type_combo.currentData()
        self._build_form(type_key)
        self._editing_id = ""
        self._type_combo.setEnabled(True)
        self._list.setCurrentRow(-1)
        self._hint_label.setText(tr("ui.dialogs.settings_dialog.SettingsDialog._on_add.1", get_spec(type_key).label))
        self._test_result.setText("")

    def _on_delete(self) -> None:
        current = self._list.currentItem()
        if current is None:
            return
        config_id = current.data(Qt.ItemDataRole.UserRole)
        config = self._manager.get(config_id)
        if config is None:
            return
        self._manager.remove(config_id)
        self._editing_id = ""
        self._load_list()
        self._select_first()

    @pyqtSlot()
    def _on_test(self) -> None:
        config = self._current_config()
        if config is None:
            return
        self._test_button.setDisabled(True)
        self._test_result.setText(tr("ui.dialogs.settings_dialog.SettingsDialog._on_test.1"))
        handle = run_in_thread(self._manager.test_connection, config)
        self._active_handles.append(handle)
        handle.worker.result.connect(lambda text: self._on_test_result(text, handle))
        handle.worker.failed.connect(lambda msg: self._on_test_failed(msg, handle))

    def _on_test_result(self, text: str, handle) -> None:
        self._test_result.setText(tr("ui.dialogs.settings_dialog.SettingsDialog._on_test_result.1", text))
        set_state(self._test_result, "success")
        self._finish_test(handle)

    def _on_test_failed(self, message: str, handle) -> None:
        self._test_result.setText(tr("ui.dialogs.settings_dialog.SettingsDialog._on_test_failed.1", message))
        set_state(self._test_result, "danger")
        self._finish_test(handle)

    def _finish_test(self, handle) -> None:
        self._test_button.setDisabled(False)
        if handle in self._active_handles:
            self._active_handles.remove(handle)

    # ---- 拉取模型列表 ----
    @pyqtSlot()
    def _on_fetch_models(self) -> None:
        button = self._fetch_button
        if button is None:
            return
        # 不校验必填项：模型往往还没填，正是要靠这次结果去填
        config = self._current_config()
        generation = self._form_generation
        button.setDisabled(True)
        button.setText(tr("ui.dialogs.settings_dialog.SettingsDialog._on_fetch_models.1"))
        self._test_result.setText(tr("ui.dialogs.settings_dialog.SettingsDialog._on_fetch_models.2"))
        set_state(self._test_result, "")
        handle = run_in_thread(self._manager.list_models, config)
        self._active_handles.append(handle)
        handle.worker.result.connect(
            lambda models: self._on_models(models, handle, generation)
        )
        handle.worker.failed.connect(
            lambda msg: self._on_models_failed(msg, handle, generation)
        )

    def _on_models(self, models: list[str], handle, generation: int) -> None:
        if generation != self._form_generation:
            # 期间用户切换了配置，结果与当前表单无关，直接丢弃
            self._finish_fetch(handle, generation)
            return
        self._finish_fetch(handle, generation)
        if not models:
            self._test_result.setText(tr("ui.dialogs.settings_dialog.SettingsDialog._on_models.1"))
            set_state(self._test_result, "warning")
            return
        self._test_result.setText(tr("ui.dialogs.settings_dialog.SettingsDialog._on_models.2", len(models)))
        set_state(self._test_result, "success")
        self._show_model_menu(models)

    def _on_models_failed(self, message: str, handle, generation: int) -> None:
        if generation != self._form_generation:
            self._finish_fetch(handle, generation)
            return
        self._finish_fetch(handle, generation)
        self._test_result.setText(tr("ui.dialogs.settings_dialog.SettingsDialog._on_models_failed.1", message))
        set_state(self._test_result, "danger")

    def _finish_fetch(self, handle, generation: int) -> None:
        if generation == self._form_generation and self._fetch_button is not None:
            self._fetch_button.setDisabled(False)
            self._fetch_button.setText(tr("ui.dialogs.settings_dialog.SettingsDialog._finish_fetch.1"))
        if handle in self._active_handles:
            self._active_handles.remove(handle)

    def _show_model_menu(self, models: list[str]) -> None:
        """在按钮下方弹出模型菜单，选中即写入模型输入框。"""
        button = self._fetch_button
        edit = self._field_edits.get("model")
        if button is None or edit is None:
            return
        menu = QMenu(button)
        for name in models:
            action = menu.addAction(name)
            action.triggered.connect(lambda _checked=False, value=name: edit.setText(value))
        menu.exec(button.mapToGlobal(QPoint(0, button.height())))

    def _commit_form(self) -> None:
        """把当前表单内容写回到正在编辑的配置。"""
        if not self._editing_id or not self._field_edits:
            return
        config = self._manager.get(self._editing_id)
        if config is None:
            return
        config.values.update(self._collect_form_values())

    def refresh_skills(self) -> None:
        """Skills 目录热更新时同步列表，保留用户尚未提交的勾选。"""
        self._skills_page.reload()

    def refresh_rules(self) -> None:
        """规则目录热更新时同步列表，保留未提交的勾选与编辑器里的未保存内容。"""
        self._rules_page.reload()

    def accept(self) -> None:
        """保存各页签的内容；任一侧校验失败就留在对话框里。"""
        error = self._mcp_page.commit()
        if error:
            self._tabs.setCurrentWidget(self._mcp_page)
            self._mcp_page.show_error(tr("ui.dialogs.settings_dialog.SettingsDialog.accept.1", error))
            return

        error = self._skills_page.commit()
        if error:
            self._tabs.setCurrentWidget(self._skills_page)
            self._skills_page.show_error(tr("ui.dialogs.settings_dialog.SettingsDialog.accept.2", error))
            return

        error = self._rules_page.commit()
        if error:
            self._tabs.setCurrentWidget(self._rules_page)
            self._rules_page.show_error(tr("ui.dialogs.settings_dialog.SettingsDialog.accept.3", error))
            return

        if self._editing_id:
            self._commit_form()
        elif self._field_edits:
            # 新建配置：表单有内容才保存
            config = self._current_config()
            if config is not None:
                try:
                    config.validate()
                except ValueError as exc:
                    self._tabs.setCurrentIndex(0)
                    self._test_result.setText(tr("ui.dialogs.settings_dialog.SettingsDialog.accept.4", exc))
                    set_state(self._test_result, "danger")
                    return
                self._manager.add(config)
        self._settings.theme_mode = self._theme_combo.currentData()
        self._settings.sync()
        super().accept()

    def reject(self) -> None:
        """取消时把预览过的主题还原，避免留下未提交的状态。"""
        if self._theme_combo.currentData() != self._initial_theme_mode:
            app = QApplication.instance()
            if app is not None:
                apply_theme_mode(app, self._initial_theme_mode)
        super().reject()
