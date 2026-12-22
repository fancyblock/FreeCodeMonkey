"""主窗口：装配工作区、Provider 与 agent 循环。

窗口本身不含任何 agent 逻辑：它只负责把界面操作翻译成 runtime 调用，
再把 runtime 事件渲染成界面元素。
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Callable

from langchain_core.messages import BaseMessage
from PyQt6.QtCore import QStandardPaths, Qt, pyqtSlot
from PyQt6.QtGui import QAction, QActionGroup
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from app.agent import (
    AgentEvent,
    AgentRuntime,
    ApprovalDecision,
    ApprovalRequest,
    AutoApprove,
    Workspace,
)
from app.agent import events as E
from app.agent.runtime import summarize_call, trim_history
from app.config import Settings
from app.constants import (
    APP_NAME,
    APP_VERSION,
    DEFAULT_CONTEXT_WINDOW,
    MAX_SESSIONS,
    MAX_WORKSPACE_HISTORY,
)
from app.core import (
    EffortSupport,
    ProviderManager,
    get_spec,
    reasoning_effort_support,
)
from app.i18n import SUPPORTED_LOCALE_CODES, tr
from app.mcp import DISABLED_ERROR, McpClientManager, McpServerStore
from app.mcp.tools import build_mcp_tools
from app.rules import (
    RULES_DIR_NAME,
    SCOPE_PROJECT,
    SCOPE_USER,
    RuleRegistry,
)
from app.rules import parse_disabled as parse_disabled_rules
from app.skills import SkillRegistry, parse_disabled, parse_granted
from app.skills.loader import SKILLS_DIR_NAME
from app.skills.permissions import SkillPolicy
from app.ui import attention, sound
from app.ui.agent_bridge import APPROVAL_TIMEOUT_REASON, AgentBridge
from app.ui.dialogs import FilePreviewDialog, SettingsDialog
from app.ui.export import (
    default_bulk_export_name,
    default_export_dir,
    default_export_name,
    session_to_markdown,
    sessions_to_markdown,
    write_markdown,
)
from app.ui.icons import icon
from app.ui.relaunch import relaunch
from app.ui.rules_watcher import RulesWatcher
from app.ui.skills_watcher import SkillsWatcher
from app.ui.sessions import (
    DEFAULT_TITLE,
    SAVED_FALLBACK,
    SAVE_FAILED,
    QueuedTask,
    Session,
    SessionStore,
    make_title,
    migrate_legacy_sessions,
    same_workspace,
)
from app.ui.widgets import (
    ChatView,
    FileTree,
    McpPicker,
    PromptInput,
    PromptList,
    SessionList,
    SkillPanel,
    TaskQueuePanel,
)
from app.ui.widgets.prompt_input import effort_text
from app.workers import release_handle, run_in_thread

# 会改动工作区文件系统的工具；新增写类工具时要在这里登记
_MUTATING_TOOLS = frozenset({"edit_file", "run_command", "run_skill_script"})

# 下拉框里固定那一项「选择目录…」的标识
_WORKSPACE_PICK = "__pick_directory__"


class MainWindow(QMainWindow):
    """应用主窗口。"""

    def __init__(
        self,
        settings: Settings,
        manager: ProviderManager,
        store_factory: Callable[[Path], SessionStore] | None = None,
    ) -> None:
        super().__init__()
        self._settings = settings
        self._manager = manager
        # 会话按工作区存放：切工作区就要换一个 store，所以注入的是工厂而不是实例
        self._store_factory = store_factory or (lambda root: SessionStore(root))
        self._sessions: list[Session] = []
        self._active_session_id = ""
        # 保持任务句柄的引用，防止被垃圾回收导致线程提前销毁
        self._active_handles: list = []
        # 会话内的多轮消息（不持久化）
        self._history: list[BaseMessage] = []
        # 每个会话在右侧 Skills 面板里取消的 skill_id；只在内存里，不写配置
        self._session_excluded: dict[str, set[str]] = {}
        self._runtime: AgentRuntime | None = None
        self._bridge: AgentBridge | None = None
        self._workspace_root = self._initial_workspace()
        self._workspace_history = self._load_workspace_history()
        # 当前工作区的会话存储；切工作区时跟着换
        self._session_store = self._store_factory(self._workspace_root)
        # 存不进工作区时只提示一次，别每条消息都跳出来
        self._store_notice_shown = False
        # 本次任务是否改过文件；任务结束时决定要不要刷新文件树
        self._files_changed = False
        # 确认卡出现前的上下分栏比例，确认完按原样还回去
        self._input_sizes: list[int] | None = None
        # MCP：连接在后台建立，工具清单缓存下来供每次任务复用
        self._mcp = McpClientManager()
        self._mcp_handle = None
        # 连接进行中又改了配置：等这一轮结束后再按新配置重连
        self._mcp_dirty = False
        # Skills：两层目录的扫描结果，提交任务时才生成清单与只读工具。
        # 用户级目录与会话存储共用 AppDataLocation，保持路径口径一致。
        user_skills_dir = Path(
            QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
        ) / SKILLS_DIR_NAME
        self._skills = SkillRegistry(
            self._workspace_root,
            user_dir=user_skills_dir,
            disabled=parse_disabled(settings.disabled_skills_json),
        )
        # Rules：项目级在 工作区 .free-code-monkey/rules/（独立于 sessions.json），
        # 全局规则在用户级 AppDataLocation/rules/ 下（与会话/技能同口径）；每轮任务
        # 开始时整体注入 system prompt。停用名单记在 QSettings 里，规则文件本身
        # 留在各自的目录。
        user_rules_dir = Path(
            QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
        ) / RULES_DIR_NAME
        self._rules = RuleRegistry(
            self._workspace_root,
            user_dir=user_rules_dir,
            disabled=parse_disabled_rules(settings.disabled_rules_json),
        )

        self._chat_view = ChatView()
        # 权限档位不持久化：每次启动都从「默认权限」开始，避免完全访问被无声继承
        self._prompt_input = PromptInput()
        self._prompt_list = PromptList()
        self._session_list = SessionList()
        self._file_tree = FileTree()
        self._skill_panel = SkillPanel()
        self._task_queue = TaskQueuePanel()
        self._provider_combo = QComboBox()
        self._workspace_combo = QComboBox()
        self._mcp_picker = McpPicker()

        self._build_ui()
        self._create_actions()
        self._create_menus()
        self._connect_signals()
        self._refresh_providers()
        self._sync_workspace_combo()
        self._refresh_mcp_picker()
        self._file_tree.set_root(self._workspace_root)
        self._restore_state()
        self._restore_sessions()
        # MCP server 冷启动可能要几秒：放后台连，窗口先出来
        self._start_mcp()
        self._setup_skills_watcher()
        self._sync_skills()
        self._setup_rules_watcher()

    # ---- 构建 ----
    def _build_ui(self) -> None:
        self.setWindowTitle(f"{APP_NAME}  v{APP_VERSION}")
        # 右侧有 Skills 与任务队列两栏，初始宽度要给对话区留出足够的空间
        self.resize(1320, 780)

        # 下拉框列出用过的目录和固定的「选择目录…」；长路径靠悬停看全
        self._workspace_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self._workspace_combo.setMinimumContentsLength(24)
        self._workspace_combo.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed
        )
        self._workspace_combo.setToolTip(str(self._workspace_root))
        self._workspace_combo.activated.connect(self._on_workspace_activated)

        # 模型与工作区合成一行，省下一条栏的垂直空间；末尾再挂一个 MCP 开关
        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)
        toolbar.addWidget(QLabel(tr("ui.main_window.MainWindow._build_ui.1")))
        toolbar.addWidget(self._provider_combo, 3)
        toolbar.addSpacing(10)
        toolbar.addWidget(QLabel(tr("ui.main_window.MainWindow._build_ui.2")))
        toolbar.addWidget(self._workspace_combo, 2)
        toolbar.addSpacing(10)
        toolbar.addWidget(self._mcp_picker)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(self._chat_view)
        splitter.addWidget(self._prompt_input)
        splitter.setStretchFactor(0, 4)
        splitter.setStretchFactor(1, 1)
        splitter.setHandleWidth(6)
        self._main_splitter = splitter

        # 左栏上中下三段：文件树 / 会话 / 提示词，中间都可拖动
        left = QSplitter(Qt.Orientation.Vertical)
        left.addWidget(self._file_tree)
        left.addWidget(self._session_list)
        left.addWidget(self._prompt_list)
        left.setStretchFactor(0, 3)
        left.setStretchFactor(1, 3)
        left.setStretchFactor(2, 2)
        left.setCollapsible(0, False)
        left.setCollapsible(1, False)
        left.setCollapsible(2, False)
        left.setMinimumWidth(180)
        # 会话面板底部多了两个导出按钮，留够高度让列表至少能显示几行
        left.setSizes([250, 220, 160])
        left.setHandleWidth(6)

        # 四栏：左列（文件/会话/提示词） / 对话+输入 / 任务队列 / Skills 勾选栏。
        # 任务队列排在对话区右边：它跟着会话走，看任务时视线贴着对话内容最顺。
        # 后两栏都可以拖到 0 隐藏，也可以用「编辑」菜单里的两项切换显隐。
        body = QSplitter(Qt.Orientation.Horizontal)
        body.addWidget(left)
        body.addWidget(splitter)
        body.addWidget(self._task_queue)
        body.addWidget(self._skill_panel)
        body.setStretchFactor(0, 0)
        body.setStretchFactor(1, 1)
        body.setStretchFactor(2, 0)
        body.setStretchFactor(3, 0)
        body.setCollapsible(0, False)
        body.setCollapsible(1, False)
        body.setCollapsible(2, True)
        body.setCollapsible(3, True)
        body.setSizes([240, 520, 240, 220])
        body.setHandleWidth(6)
        self._body_splitter = body
        self._left_splitter = left

        container = QWidget()
        # 全局 QSS 靠这个 objectName 给窗口底色
        container.setObjectName("root")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(10, 8, 10, 10)
        layout.setSpacing(8)
        layout.addLayout(toolbar)
        layout.addWidget(body)
        self.setCentralWidget(container)

        self.statusBar().showMessage(tr("ui.main_window.MainWindow._build_ui.3"))

    def _create_actions(self) -> None:
        self._workspace_action = QAction(tr("ui.main_window.MainWindow._create_actions.1"), self)
        self._workspace_action.setIcon(icon("folder", size=14))
        self._workspace_action.triggered.connect(self._choose_workspace)

        self._settings_action = QAction(tr("ui.main_window.MainWindow._create_actions.2"), self)
        self._settings_action.setIcon(icon("settings", size=14))
        # 不走 triggered 的 checked 参数：这里只想要一次无参调用
        self._settings_action.triggered.connect(lambda: self._open_settings())

        self._clear_action = QAction(tr("ui.main_window.MainWindow._create_actions.3"), self)
        self._clear_action.triggered.connect(self._clear_history)

        self._about_action = QAction(tr("ui.main_window.MainWindow._create_actions.4"), self)
        self._about_action.triggered.connect(self._show_about)

        self._skills_panel_action = QAction(tr("ui.main_window.MainWindow._create_actions.5"), self)
        self._skills_panel_action.setCheckable(True)
        self._skills_panel_action.setChecked(True)
        self._skills_panel_action.setToolTip(tr("ui.main_window.MainWindow._create_actions.6"))
        self._skills_panel_action.triggered.connect(self._on_toggle_skills_panel)

        self._task_queue_action = QAction(tr("ui.main_window.MainWindow._create_actions.7"), self)
        self._task_queue_action.setCheckable(True)
        self._task_queue_action.setChecked(True)
        self._task_queue_action.setToolTip(tr("ui.main_window.MainWindow._create_actions.8"))
        self._task_queue_action.triggered.connect(self._on_toggle_task_queue_panel)

        self._quit_action = QAction(tr("ui.main_window.MainWindow._create_actions.9"), self)
        self._quit_action.triggered.connect(self.close)

    def _create_menus(self) -> None:
        file_menu = self.menuBar().addMenu(tr("ui.main_window.MainWindow._create_menus.1"))
        file_menu.addAction(self._workspace_action)
        file_menu.addSeparator()
        file_menu.addAction(self._quit_action)

        edit_menu = self.menuBar().addMenu(tr("ui.main_window.MainWindow._create_menus.2"))
        edit_menu.addAction(self._clear_action)
        edit_menu.addAction(self._settings_action)
        edit_menu.addAction(self._task_queue_action)
        edit_menu.addAction(self._skills_panel_action)

        # 语言子菜单：列出所有支持的语言（用各语言自己的名字），单选后提示重启
        self._language_menu = self.menuBar().addMenu(
            tr("ui.main_window.MainWindow._create_menus.4")
        )
        self._language_group = QActionGroup(self)
        self._language_group.setExclusive(True)
        self._language_actions: dict[str, QAction] = {}
        language_labels = {
            "zh-CN": tr("locale.zh-CN.name"),
            "en-US": tr("locale.en-US.name"),
        }
        for code in SUPPORTED_LOCALE_CODES:
            action = QAction(language_labels.get(code, code), self)
            action.setCheckable(True)
            action.setChecked(code == self._settings.locale)
            action.setData(code)
            action.triggered.connect(
                lambda _checked=False, value=code: self._on_language_selected(value)
            )
            self._language_group.addAction(action)
            self._language_menu.addAction(action)
            self._language_actions[code] = action

        help_menu = self.menuBar().addMenu(tr("ui.main_window.MainWindow._create_menus.3"))
        help_menu.addAction(self._about_action)

    def _on_language_selected(self, code: str) -> None:
        """菜单里选了新语言：先保存设置，再询问是否立即重启应用。"""
        if code not in self._language_actions or code == self._settings.locale:
            return
        self._settings.locale = code
        self._settings.sync()
        label = self._language_actions[code].text()
        if self._confirm_language_restart(label):
            if relaunch():
                app = QApplication.instance()
                if app is not None:
                    app.quit()
                return
            QMessageBox.warning(
                self,
                tr("ui.main_window.MainWindow._on_language_selected.1"),
                tr("ui.main_window.MainWindow._on_language_selected.5", APP_NAME),
            )
        else:
            self.statusBar().showMessage(
                tr("ui.main_window.MainWindow._on_language_selected.6"), 5000
            )

    def _confirm_language_restart(self, label: str) -> bool:
        """询问是否立即重启，让新语言在整个应用里生效。"""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(tr("ui.main_window.MainWindow._on_language_selected.1"))
        box.setText(
            tr(
                "ui.main_window.MainWindow._on_language_selected.2",
                label,
                APP_NAME,
            )
        )
        restart_button = box.addButton(
            tr("ui.main_window.MainWindow._on_language_selected.3"),
            QMessageBox.ButtonRole.AcceptRole,
        )
        box.addButton(
            tr("ui.main_window.MainWindow._on_language_selected.4"),
            QMessageBox.ButtonRole.RejectRole,
        )
        box.setDefaultButton(restart_button)
        box.exec()
        return box.clickedButton() is restart_button

    def _connect_signals(self) -> None:
        self._prompt_input.submitted.connect(self._on_submit)
        self._prompt_input.stop_requested.connect(self._on_stop)
        self._prompt_input.new_session_requested.connect(self._on_new_session)
        self._prompt_input.approval_resolved.connect(self._on_approval_resolved)
        self._prompt_input.approval_size_changed.connect(self._fit_input_pane)
        self._prompt_input.permission_changed.connect(self._on_permission_changed)
        self._prompt_list.prompt_activated.connect(self._jump_to_prompt)
        self._session_list.session_activated.connect(self._on_session_activated)
        self._session_list.session_delete_requested.connect(self._on_delete_session)
        self._session_list.session_move_requested.connect(self._on_move_session)
        self._session_list.export_current_requested.connect(self._on_export_current)
        self._session_list.export_all_requested.connect(self._on_export_all)
        self._file_tree.file_activated.connect(self._open_preview)
        self._skill_panel.excluded_changed.connect(self._on_panel_excluded_changed)
        self._task_queue.enabled_changed.connect(self._on_queue_enabled_changed)
        self._task_queue.task_added.connect(self._on_queue_task_added)
        self._task_queue.task_deleted.connect(self._on_queue_task_deleted)
        self._task_queue.task_edited.connect(self._on_queue_task_edited)
        self._task_queue.queue_cleared.connect(self._on_queue_cleared)
        self._provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        self._mcp_picker.server_toggled.connect(self._on_mcp_toggled)
        self._mcp_picker.manage_requested.connect(self._open_mcp_settings)

    # ---- Provider ----
    def _refresh_providers(self) -> None:
        """重新填充下拉框并恢复选中项。"""
        self._provider_combo.blockSignals(True)
        self._provider_combo.clear()
        configs = self._manager.providers
        for config in configs:
            label = f"{config.name} · {get_spec(config.type).label}"
            self._provider_combo.addItem(label, config.id)

        active_id = self._manager.active_id
        if active_id:
            index = self._provider_combo.findData(active_id)
            if index >= 0:
                self._provider_combo.setCurrentIndex(index)
        elif configs:
            self._provider_combo.setCurrentIndex(0)
            first_id = self._provider_combo.itemData(0)
            if first_id is not None:
                self._manager.active_id = str(first_id)
        self._provider_combo.blockSignals(False)

        has_provider = len(configs) > 0
        self._prompt_input.setDisabled(not has_provider)
        self._prompt_input.set_context_window(self._active_context_window())
        self._apply_effort_support()
        if has_provider:
            self.statusBar().showMessage(tr("ui.main_window.MainWindow._refresh_providers.1"))
        else:
            self.statusBar().showMessage(tr("ui.main_window.MainWindow._refresh_providers.2"))

    @pyqtSlot(int)
    def _on_provider_changed(self, index: int) -> None:
        provider_id = self._provider_combo.itemData(index)
        if provider_id:
            self._manager.active_id = str(provider_id)
            self._prompt_input.set_context_window(self._active_context_window())
            self._apply_effort_support()

    def _apply_effort_support(self) -> None:
        """按当前模型的真实能力决定「推理强度」是可选、置灰还是整行不显示。"""
        config = self._manager.active_config
        support = (
            reasoning_effort_support(config.type, config.values)
            if config is not None
            else EffortSupport(mode="hidden")
        )
        self._prompt_input.set_effort_support(support)

    def _active_context_window(self) -> int:
        config = self._manager.active_config
        return config.context_window if config is not None else DEFAULT_CONTEXT_WINDOW

    # ---- 工作区 ----
    def _initial_workspace(self) -> Path:
        configured = self._settings.workspace_root.strip()
        if configured:
            candidate = Path(configured).expanduser()
            if candidate.is_dir():
                return candidate.resolve()
        return Path.cwd().resolve()

    def _load_workspace_history(self) -> list[str]:
        """读历史目录：去重、保持原有顺序（最近的在前）。"""
        seen: list[str] = []
        for path in self._settings.workspace_history:
            if path not in seen:
                seen.append(path)
        return seen[:MAX_WORKSPACE_HISTORY]

    def _remember_workspace(self, root: Path) -> None:
        """把目录挪到历史最前面，并落盘。"""
        path = str(root)
        self._workspace_history = [
            path,
            *(item for item in self._workspace_history if item != path),
        ][:MAX_WORKSPACE_HISTORY]
        self._settings.workspace_history = self._workspace_history
        self._settings.sync()

    def _forget_workspace(self, path: str) -> None:
        """目录已经不存在：从历史和下拉框里移除。"""
        if path not in self._workspace_history:
            return
        self._workspace_history = [
            item for item in self._workspace_history if item != path
        ]
        self._settings.workspace_history = self._workspace_history
        self._settings.sync()

    def _sync_workspace_combo(self) -> None:
        """按「当前目录 → 其他历史目录 → 分隔线 → 选择目录…」重建下拉项。"""
        combo = self._workspace_combo
        current = str(self._workspace_root)
        entries = [current]
        for path in self._workspace_history:
            if path not in entries:
                entries.append(path)

        combo.blockSignals(True)
        try:
            combo.clear()
            for path in entries:
                combo.addItem(path, path)
            combo.insertSeparator(combo.count())
            combo.addItem(tr("ui.main_window.MainWindow._sync_workspace_combo.1"), _WORKSPACE_PICK)
            index = combo.findData(current)
            combo.setCurrentIndex(index if index >= 0 else combo.count() - 1)
            combo.setToolTip(current)
        finally:
            combo.blockSignals(False)

    @pyqtSlot(int)
    def _on_workspace_activated(self, index: int) -> None:
        """用户从下拉框里选了某一项。"""
        data = self._workspace_combo.itemData(index)
        if data == _WORKSPACE_PICK:
            self._choose_workspace()
            return
        if not isinstance(data, str) or not data:
            # 分隔线之类没有实际目录的项，把显示恢复到当前工作区
            self._sync_workspace_combo()
            return

        target = Path(data)
        if not target.is_dir():
            self._chat_view.append_system(tr("ui.main_window.MainWindow._on_workspace_activated.1", data))
            self._forget_workspace(data)
            self._sync_workspace_combo()
            return

        target = target.resolve()
        if target == self._workspace_root:
            self._sync_workspace_combo()
            return
        if self._active_handles:
            self._chat_view.append_system(tr("ui.main_window.MainWindow._on_workspace_activated.2"))
            self._sync_workspace_combo()
            return
        self._apply_workspace(target)

    def _choose_workspace(self) -> None:
        if self._active_handles:
            self._chat_view.append_system(tr("ui.main_window.MainWindow._choose_workspace.1"))
            self._sync_workspace_combo()
            return
        directory = QFileDialog.getExistingDirectory(
            self, tr("ui.main_window.MainWindow._choose_workspace.2"), str(self._workspace_root)
        )
        if not directory:
            self._sync_workspace_combo()
            return
        path = Path(directory)
        if not path.is_dir():
            self._chat_view.append_system(tr("ui.main_window.MainWindow._choose_workspace.3", directory))
            self._sync_workspace_combo()
            return
        self._apply_workspace(path.resolve())

    def _apply_workspace(self, root: Path) -> None:
        """切换工作区：更新配置、文件树、下拉列表与会话界面。

        会话是按工作区隔离的：先把当前内容存回旧工作区的会话，再铺开
        目标工作区自己的会话列表、提示词与对话记录。
        """
        previous = self._workspace_root
        # 先存档，切回来时还能接着看
        self._save_active_session()
        self._workspace_root = root
        self._settings.workspace_root = str(root)
        # 先把上一个目录留在历史里，再把新目录顶到最前
        self._remember_workspace(previous)
        self._remember_workspace(root)
        self._sync_workspace_combo()
        self._file_tree.set_root(root)
        self._skills.refresh(
            workspace_root=root,
            disabled=parse_disabled(self._settings.disabled_skills_json),
        )
        watcher = getattr(self, "_skills_watcher", None)
        if watcher is not None:
            watcher.set_dirs([self._skills.workspace_dir, self._skills.user_dir])
        self._rules.refresh(
            workspace_root=root,
            disabled=parse_disabled_rules(self._settings.disabled_rules_json),
        )
        rules_watcher = getattr(self, "_rules_watcher", None)
        if rules_watcher is not None:
            rules_watcher.set_dirs([self._rules.workspace_dir, self._rules.user_dir])
        # 工作区一换就是另一组会话：本轮强制加载与会话级排除都不带过去
        self._session_excluded.clear()
        self._skills.set_session_excluded(())
        self._skill_panel.set_excluded(())
        self._prompt_input.clear_skill_selection()
        self._sync_skills()
        self._files_changed = False
        # 换工作区就换存储：会话文件在那个目录里，跟当前工作区一一对应
        self._session_store = self._store_factory(root)
        self._store_notice_shown = False
        # 进入时不写盘：目标工作区的 active 在它上次被切走时就存过了
        self._load_workspace_sessions()
        # 只写在状态栏：对话区现在装的是这个工作区自己的会话，别往里塞无关记录
        self.statusBar().showMessage(
            tr("ui.main_window.MainWindow._apply_workspace.1", root, len(self._skills.enabled), len(self._rules.enabled))
        )

    # ---- Skills ----
    def _setup_skills_watcher(self) -> None:
        """启动目录监听；watcher 会先建好两层目录，才能挂上监听路径。"""
        self._skills_watcher = SkillsWatcher(
            [self._skills.workspace_dir, self._skills.user_dir], self
        )
        self._skills_watcher.changed.connect(self._on_skills_changed)

    # ---- Rules ----
    def _setup_rules_watcher(self) -> None:
        """启动规则目录监听；watcher 会先建好两层规则目录，才能挂上监听路径。"""
        self._rules_watcher = RulesWatcher(
            [self._rules.workspace_dir, self._rules.user_dir], self
        )
        self._rules_watcher.changed.connect(self._on_rules_changed)

    @pyqtSlot()
    def _on_rules_changed(self) -> None:
        """规则目录变了就重扫；本轮提示词是提交时的快照，重扫只影响下一轮。"""
        self._rules.refresh(
            disabled=parse_disabled_rules(self._settings.disabled_rules_json)
        )
        if self._active_handles:
            return
        self.statusBar().showMessage(
            tr("ui.main_window.MainWindow._on_rules_changed.1", len(self._rules.enabled))
            + (tr("ui.main_window.MainWindow._on_rules_changed.2", len(self._rules.issues)) if self._rules.issues else ""),
            5000,
        )

    def _sync_skills(self, announce: bool = True) -> None:
        """扫描/停用变化后同步右侧面板与输入框菜单。

        面板列出全部 skill（含停用），菜单只列本会话可用项；任务运行中
        只改选项，不抢状态栏。
        """
        overridden = self._skills.overridden
        note = tr("ui.main_window.MainWindow._sync_skills.1") + tr("punctuation.list_sep").join(overridden) if overridden else ""
        self._skill_panel.set_skills(
            self._skills.skills, self._skills.disabled, note=note
        )
        # set_skills 会丢掉已消失或已停用的排除项，用清理后的集合同步下游
        self._apply_skill_exclusion(self._skill_panel.excluded())
        if announce:
            self.statusBar().showMessage(
                tr("ui.main_window.MainWindow._sync_skills.2", len(self._skills.available), len(self._skills.enabled))
                + (tr("ui.main_window.MainWindow._sync_skills.3", len(self._skills.issues)) if self._skills.issues else ""),
                6000,
            )

    def _apply_skill_exclusion(
        self, ids: set[str] | list[str], *, announce: bool = False
    ) -> None:
        """把面板的排除集合灌进 registry 与输入框菜单。

        只改内存状态：右侧面板的选择按会话保存在 ``_session_excluded``，
        由调用方在用户真正改勾选时写入。
        """
        excluded = set(ids)
        self._skills.set_session_excluded(excluded)
        self._prompt_input.set_skills(self._skills.available)
        if announce:
            self.statusBar().showMessage(
                tr("ui.main_window.MainWindow._apply_skill_exclusion.1", len(self._skills.available)),
                5000,
            )

    @pyqtSlot(list)
    def _on_panel_excluded_changed(self, ids: list) -> None:
        """用户改了勾选：按会话记住，并立刻更新下一轮工具表的数据源。"""
        excluded = {item for item in ids if isinstance(item, str)}
        self._session_excluded[self._active_session_id] = excluded
        self._apply_skill_exclusion(excluded, announce=True)

    @pyqtSlot(bool)
    def _on_toggle_skills_panel(self, visible: bool) -> None:
        """「编辑 → Skills 面板」：隐藏时 splitter 会让对话区自动占满。"""
        self._skill_panel.setVisible(visible)

    @pyqtSlot(bool)
    def _on_toggle_task_queue_panel(self, visible: bool) -> None:
        """「编辑 → 任务队列面板」：只影响显示，队列照旧按开关推进。"""
        self._task_queue.setVisible(visible)

    @pyqtSlot()
    def _on_skills_changed(self) -> None:
        """目录变了就重扫；本轮工具表是提交时的快照，重扫只影响下一轮。"""
        self._skills.refresh(
            disabled=parse_disabled(self._settings.disabled_skills_json)
        )
        self._sync_skills(announce=not bool(self._active_handles))

    def _resolve_selected_skills(self, task: str) -> tuple[list[str], bool]:
        """返回 (本轮要加载正文的 skill 名字, 是否来自关键词预选)。

        手动勾选优先：只有用户一个都没选、且设置里开了开关时才做预选；
        预选会写回选择器，因此用户看得到、也能在下一轮取消。
        """
        names = self._prompt_input.selected_skills()
        if names or not self._settings.skills_auto_match:
            return names, False
        hits = self._skills.match(task)
        if not hits:
            return names, False
        self._prompt_input.preload_skills(hits)
        return hits, True

    @pyqtSlot(str)
    def _open_preview(self, rel_path: str) -> None:
        """双击文件树里的文件：弹只读预览。"""
        FilePreviewDialog(self._workspace_root, rel_path, self).exec()

    # ---- 会话 ----
    def _restore_sessions(self) -> None:
        """启动时读出当前工作区的会话，并铺开上次用的那一轮。"""
        self._load_workspace_sessions()

    def _workspace_candidates(self) -> list[str]:
        """反推旧会话归属时的候选目录：当前工作区优先，其次是用过的目录。"""
        return [str(self._workspace_root), *self._workspace_history]

    def _load_workspace_sessions(self, prefer_id: str = "") -> None:
        """读当前工作区的会话文件，首次打开时认领旧全局文件里的会话。

        ``prefer_id`` 是「想激活哪一轮」；不传就用文件里记的 active。
        """
        store = self._session_store
        first_open = not store.exists()
        migrated = 0
        if first_open:
            claimed = migrate_legacy_sessions(
                self._workspace_root,
                self._workspace_candidates(),
                store.legacy_path,
                store.ledger_path,
            )
            if claimed:
                store.save(claimed, "")
                migrated = len(claimed)

        sessions, active_id = store.load()
        self._sessions = sessions
        self._activate_workspace_session(prefer_id or active_id)
        if migrated:
            # 只有真的认领到东西才写盘：空着手打开一个工作区不该凭空多出文件
            self._save_store()
            self.statusBar().showMessage(
                tr("ui.main_window.MainWindow._load_workspace_sessions.1", migrated, self._workspace_root)
            )

    def _save_store(self) -> None:
        """把当前的会话列表写回本工作区，并在写不进时提醒一次。"""
        result = self._session_store.save(self._sessions, self._active_session_id)
        if result == SAVED_FALLBACK and not self._store_notice_shown:
            self._store_notice_shown = True
            self.statusBar().showMessage(
                tr("ui.main_window.MainWindow._save_store.1", self._session_store.fallback_path.parent)
            )
        elif result == SAVE_FAILED and not self._store_notice_shown:
            self._store_notice_shown = True
            self.statusBar().showMessage(tr("ui.main_window.MainWindow._save_store.2"))

    def _workspace_sessions(self) -> list[Session]:
        """当前工作区的会话，顺序与列表一致（新的在前）。"""
        return [
            session
            for session in self._sessions
            if same_workspace(session.workspace, self._workspace_root)
        ]

    def _activate_workspace_session(self, prefer_id: str = "") -> Session:
        """把界面切到当前工作区自己的会话。

        优先还原 ``prefer_id``（启动时记下的那轮），否则挑最近编辑过的；
        这个工作区还没有任何会话时就开一轮空白会话。
        """
        sessions = self._workspace_sessions()
        if not sessions:
            session = Session.create(workspace=str(self._workspace_root))
            self._sessions.insert(0, session)
            sessions = [session]
        target = next(
            (session for session in sessions if session.id == prefer_id), None
        )
        if target is None:
            target = max(sessions, key=lambda session: session.updated_at)
        self._active_session_id = target.id
        self._sync_session_list()
        self._load_session_content(target)
        return target

    def _trim_workspace_sessions(self) -> None:
        """每个工作区各自限量；超出只丢本工作区创建时间最早的。"""
        sessions = sorted(
            self._workspace_sessions(),
            key=lambda session: session.created_at,
            reverse=True,
        )
        if len(sessions) <= MAX_SESSIONS:
            return
        doomed = {session.id for session in sessions[MAX_SESSIONS:]}
        self._sessions = [
            session for session in self._sessions if session.id not in doomed
        ]

    def _active_session(self) -> Session:
        for session in self._sessions:
            if session.id == self._active_session_id:
                return session
        # 兜底：数据被外部改坏时补一个，避免后续到处判空
        session = Session.create(workspace=str(self._workspace_root))
        self._sessions.insert(0, session)
        self._active_session_id = session.id
        return session

    def _sync_session_list(self) -> None:
        rows = [
            (
                session.id,
                session.title,
                time.strftime("%Y-%m-%d %H:%M", time.localtime(session.created_at)),
            )
            for session in self._workspace_sessions()
        ]
        self._session_list.set_move_targets(self._move_targets())
        self._session_list.set_sessions(rows)
        self._session_list.select(self._active_session_id)

    def _move_targets(self) -> list[tuple[str, str]]:
        """右键「移动到其他工作区」可选的目录：用过的、且不是当前这个。

        显示名优先用目录名，重名时退回完整路径，免得两项看起来一模一样。
        """
        paths = [
            path
            for path in self._workspace_history
            if not same_workspace(path, self._workspace_root)
        ]
        names = [Path(path).name or path for path in paths]
        return [
            (name if names.count(name) == 1 else path, path)
            for name, path in zip(names, paths)
        ]

    @pyqtSlot(str, str)
    def _on_move_session(self, session_id: str, workspace: str) -> None:
        """把某个会话改到另一个工作区；它会从当前列表里消失。"""
        if self._active_handles:
            self.statusBar().showMessage(tr("ui.main_window.MainWindow._on_move_session.1"))
            return
        target = next(
            (item for item in self._sessions if item.id == session_id), None
        )
        if target is None or same_workspace(target.workspace, workspace):
            return
        if not Path(workspace).is_dir():
            # 历史里可能留着已经删掉的目录；别为它凭空造出隐藏目录
            self.statusBar().showMessage(tr("ui.main_window.MainWindow._on_move_session.2", workspace))
            return

        # 先把界面上的内容存回会话，移动的是最新的一份
        self._save_active_session()
        was_active = target.id == self._active_session_id
        target.workspace = workspace

        # 先写目标工作区的文件，再从当前工作区摘掉：中间出错也不会丢这一轮
        other_store = self._store_factory(Path(workspace))
        other_sessions, other_active = other_store.load()
        if not any(item.id == target.id for item in other_sessions):
            other_sessions.append(target)
        result = other_store.save(other_sessions, other_active or target.id)

        self._sessions = [item for item in self._sessions if item.id != target.id]
        if was_active:
            self._activate_workspace_session()
        else:
            self._sync_session_list()
        self._save_store()

        if result == SAVE_FAILED:
            self.statusBar().showMessage(
                tr("ui.main_window.MainWindow._on_move_session.3", target.title, workspace)
            )
            return
        self.statusBar().showMessage(tr("ui.main_window.MainWindow._on_move_session.4", target.title, workspace))

    def _load_session_content(self, session: Session) -> None:
        """把某个会话的记录铺回对话区与提示词列表，并恢复 agent 记忆。"""
        user_prompts = self._chat_view.replay(session.entries)
        self._prompt_list.clear_prompts()
        for text, mark in user_prompts:
            self._prompt_list.add_prompt(text, mark)
        self._history = session.history()
        self._files_changed = False
        self._prompt_input.reset_context()
        self._prompt_input.clear_skill_selection()
        # 会话各自的 Skills 选择：新建会话没有记录就是全部可用
        excluded = set(self._session_excluded.get(session.id, ()))
        self._skill_panel.set_excluded(excluded)
        self._apply_skill_exclusion(self._skill_panel.excluded())
        # 进度条左边的 token 标签跟着换：这一轮多少 + 整个会话多少
        self._prompt_input.set_token_usage(
            session.last_tokens_in,
            session.last_tokens_out,
            session_in=session.tokens_in,
            session_out=session.tokens_out,
        )
        # 队列跟着会话走：切过来就铺开这一轮自己的任务与开关状态
        self._sync_task_queue()
        self._session_list.select(session.id)
        # 这个会话的队列本来就开着、又刚好空闲：立刻接着跑
        self._pump_task_queue()

    def _save_active_session(self, touch: bool = True) -> None:
        """把界面上的现状写回当前会话并落盘。

        ``touch=False`` 只同步内容、不更新修改时间——导出这类只读操作不该
        让会话看起来「刚被编辑过」。
        """
        session = self._active_session()
        session.entries = self._chat_view.entries()
        session.set_history(self._history)
        if touch:
            session.updated_at = time.time()
        titled = self._refresh_title(session)
        self._save_store()
        if titled:
            self._sync_session_list()

    @staticmethod
    def _refresh_title(session: Session) -> bool:
        """还没有标题时，用第一条用户消息补上；返回标题是否变了。

        调用前 session.entries 必须已经是最新的（_save_active_session 会先同步）。
        """
        if session.title != DEFAULT_TITLE:
            return False
        for entry in session.entries:
            if (
                isinstance(entry, (list, tuple))
                and len(entry) >= 3
                and entry[0] == "msg"
                and entry[1] == "user"
            ):
                session.title = make_title(str(entry[2]))
                return True
        return False

    def _switch_session(self, session: Session) -> None:
        """切到另一个会话：先存档当前，再铺开目标会话。"""
        self._save_active_session()
        self._active_session_id = session.id
        self._load_session_content(session)
        self._save_store()

    @pyqtSlot(str)
    def _on_session_activated(self, session_id: str) -> None:
        """双击会话列表里的一项。"""
        if self._active_handles:
            self.statusBar().showMessage(tr("ui.main_window.MainWindow._on_session_activated.1"))
            self._session_list.select(self._active_session_id)
            return
        if not session_id or session_id == self._active_session_id:
            return
        target = next(
            (item for item in self._sessions if item.id == session_id), None
        )
        if target is None:
            # 列表与内存对不上（数据被外部改坏）：重读一遍当前工作区
            self._load_workspace_sessions()
            return
        if not same_workspace(target.workspace, self._workspace_root):
            # 列表只展示当前工作区的会话，别的工作区的不该被切进来
            self._sync_session_list()
            return
        self._switch_session(target)
        self.statusBar().showMessage(tr("ui.main_window.MainWindow._on_session_activated.2", target.title))

    @pyqtSlot()
    def _on_new_session(self) -> None:
        """新建一轮会话：当前会话留在列表里，界面换成空白的一份。"""
        if self._active_handles:
            self.statusBar().showMessage(tr("ui.main_window.MainWindow._on_new_session.1"))
            return
        self._save_active_session()
        session = Session.create(workspace=str(self._workspace_root))
        self._sessions.insert(0, session)
        # 超出上限只丢本工作区最旧的；刚建的这个在最前面，不会被丢
        self._trim_workspace_sessions()
        self._active_session_id = session.id
        self._sync_session_list()
        self._load_session_content(session)
        self._save_store()
        self.statusBar().showMessage(tr("ui.main_window.MainWindow._on_new_session.2"))

    @pyqtSlot(str)
    def _on_delete_session(self, session_id: str) -> None:
        """右键删除一个会话；删的是当前会话时自动切到相邻的一个。"""
        if self._active_handles:
            self.statusBar().showMessage(tr("ui.main_window.MainWindow._on_delete_session.1"))
            return
        target = next((item for item in self._sessions if item.id == session_id), None)
        if target is None:
            return
        if not self._confirm_delete(target):
            return

        was_active = target.id == self._active_session_id
        # 只在当前工作区里挑接替的会话，别的工作区不参与
        sessions = self._workspace_sessions()
        index = sessions.index(target) if target in sessions else 0
        self._sessions.remove(target)
        self._session_excluded.pop(session_id, None)
        remaining = [session for session in sessions if session.id != target.id]

        if not remaining:
            # 这个工作区至少留一个空白会话，否则界面没有可编辑的目标
            replacement = Session.create(workspace=str(self._workspace_root))
            self._sessions.append(replacement)
            self._active_session_id = replacement.id
            self._sync_session_list()
            self._load_session_content(replacement)
        elif was_active:
            # 用原来的位置接着往后挑一个，没有就取前一个
            neighbour = remaining[min(index, len(remaining) - 1)]
            self._active_session_id = neighbour.id
            self._sync_session_list()
            self._load_session_content(neighbour)
        else:
            self._sync_session_list()

        self._save_store()
        self.statusBar().showMessage(tr("ui.main_window.MainWindow._on_delete_session.2", target.title))

    # ---- 任务队列 ----
    def _sync_task_queue(self) -> None:
        """把当前会话的队列铺到右栏，并同步输入框的占用状态。

        切会话、增删改、推进与暂停都走这一处：队列栏、输入框、会话数据
        三者必须一次对齐，否则会出现「界面看着还能发」的假象。
        """
        session = self._active_session()
        self._task_queue.set_tasks(session.queue, session.queue_enabled)
        self._prompt_input.set_queue_locked(session.queue_enabled)

    @pyqtSlot(bool)
    def _on_queue_enabled_changed(self, enabled: bool) -> None:
        """用户点了队列顶部的开关：写回本会话，启用时立刻发队首。"""
        session = self._active_session()
        session.queue_enabled = bool(enabled)
        self._prompt_input.set_queue_locked(session.queue_enabled)
        if not enabled:
            self.statusBar().showMessage(
                tr("ui.main_window.MainWindow._on_queue_enabled_changed.1", len(session.queue))
            )
            return
        self.statusBar().showMessage(tr("ui.main_window.MainWindow._on_queue_enabled_changed.2", len(session.queue)))
        self._pump_task_queue()

    @pyqtSlot(str)
    def _on_queue_task_added(self, text: str) -> None:
        """新增任务：参数按当前输入框的档位记成快照，之后不再跟随改动。"""
        value = text.strip()
        if not value:
            return
        session = self._active_session()
        task = QueuedTask.create(
            value,
            mode=self._prompt_input.mode(),
            effort=self._prompt_input.effort(),
            permission=self._prompt_input.permission(),
        )
        session.queue.append(task)
        self._sync_task_queue()
        self._save_store()
        self.statusBar().showMessage(
            tr("ui.main_window.MainWindow._on_queue_task_added.1", len(session.queue), task.preview), 5000
        )

    @pyqtSlot(str)
    def _on_queue_task_deleted(self, task_id: str) -> None:
        session = self._active_session()
        remaining = [task for task in session.queue if task.id != task_id]
        if len(remaining) == len(session.queue):
            return
        session.queue = remaining
        self._sync_task_queue()
        self._save_store()

    @pyqtSlot(str, str)
    def _on_queue_task_edited(self, task_id: str, text: str) -> None:
        """改任务描述；模式/强度/权限的快照保持不变。"""
        value = text.strip()
        if not value:
            return
        session = self._active_session()
        for task in session.queue:
            if task.id == task_id:
                task.text = value
                self._sync_task_queue()
                self._save_store()
                return

    @pyqtSlot()
    def _on_queue_cleared(self) -> None:
        """清空本会话的待执行列表；确认框由队列栏自己弹。"""
        session = self._active_session()
        count = len(session.queue)
        if not count:
            return
        session.queue = []
        self._sync_task_queue()
        self._save_store()
        self.statusBar().showMessage(tr("ui.main_window.MainWindow._on_queue_cleared.1", count))

    def _pump_task_queue(self) -> None:
        """空闲时取队首发送。

        任务只有在真的启动之后才出队：起不来（没配 provider、工作区不可用）
        时它留在队首，用户补齐条件后一启用就能接着跑，不会静默丢掉。
        """
        if self._active_handles:
            return
        session = self._active_session()
        if not session.queue_enabled or not session.queue:
            return
        task = session.queue[0]
        if not self._start_task(
            task.text,
            mode=task.mode,
            effort=task.effort,
            permission=task.permission,
        ):
            return
        session.queue.pop(0)
        self._sync_task_queue()
        self._save_store()
        self._chat_view.append_system(
            tr("ui.main_window.MainWindow._pump_task_queue.1", len(session.queue))
        )

    def _pause_queue(self, reason: str) -> str:
        """停止或出错后暂停队列；返回要显示的状态栏提示（没暂停就是空串）。

        一次中断应当让整条队列停下来：用户点「停止」指望的是刹车，而不是
        「跳过这一个继续跑下一个」，出错同理。剩余任务原样保留。

        只改状态不写状态栏：调用方后面还有自己的收尾文案，谁最后写谁负责，
        所以把提示交回去由调用方决定顺序。
        """
        session = self._active_session()
        if not session.queue_enabled:
            return ""
        session.queue_enabled = False
        self._task_queue.set_enabled_state(False)
        self._prompt_input.set_queue_locked(False)
        return (
            tr("ui.main_window.MainWindow._pause_queue.1", reason, len(session.queue))
        )

    # ---- 导出 ----
    @pyqtSlot()
    def _on_export_current(self) -> None:
        """导出当前会话；先存档，保证导出的是屏幕上的最新内容。"""
        self._save_active_session(touch=False)
        session = self._active_session()
        if session.is_empty:
            QMessageBox.information(
                self, tr("ui.main_window.MainWindow._on_export_current.1"), tr("ui.main_window.MainWindow._on_export_current.2")
            )
            return
        suggested = default_export_dir() / default_export_name(session)
        self._export_markdown(
            suggested,
            lambda: session_to_markdown(session),
            tr("ui.main_window.MainWindow._on_export_current.3", session.title),
        )

    @pyqtSlot()
    def _on_export_all(self) -> None:
        """把当前工作区里所有有内容的会话导出到同一个文件。"""
        self._save_active_session(touch=False)
        # 导出的是当前工作区里的会话，别的项目的不会被混进来
        sessions = [
            session for session in self._workspace_sessions() if not session.is_empty
        ]
        if not sessions:
            QMessageBox.information(
                self, tr("ui.main_window.MainWindow._on_export_all.1"), tr("ui.main_window.MainWindow._on_export_all.2")
            )
            return
        suggested = default_export_dir() / default_bulk_export_name()
        self._export_markdown(
            suggested,
            lambda: sessions_to_markdown(sessions),
            tr("ui.main_window.MainWindow._on_export_all.3", len(sessions)),
        )

    def _export_markdown(self, suggested: Path, build, done_message: str) -> None:
        """弹保存框、写文件、报结果；三处导出共用这一段。"""
        path, _ = QFileDialog.getSaveFileName(
            self, tr("ui.main_window.MainWindow._export_markdown.1"), str(suggested), tr("ui.main_window.MainWindow._export_markdown.2")
        )
        if not path:
            return
        try:
            written = write_markdown(Path(path), build())
        except OSError as exc:
            QMessageBox.warning(self, tr("ui.main_window.MainWindow._export_markdown.3"), tr("ui.main_window.MainWindow._export_markdown.4", exc))
            return
        self.statusBar().showMessage(f"{done_message} → {written}")

    def _confirm_delete(self, session: Session) -> bool:
        """删掉就找不回来，先问一次；单独成方法方便测试替换。"""
        answer = QMessageBox.question(
            self,
            tr("ui.main_window.MainWindow._confirm_delete.1"),
            tr("ui.main_window.MainWindow._confirm_delete.2", session.title),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    # ---- 状态持久化 ----
    def _restore_state(self) -> None:
        geometry = self._settings.geometry
        if geometry is not None:
            self.restoreGeometry(geometry)

    def closeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if self._active_handles:
            # 先让工作线程有路可走：撤掉挂起的审批、请求停止
            if self._bridge is not None:
                self._bridge.abort_pending()
            if self._runtime is not None:
                self._runtime.cancel()

            stuck = []
            for handle in list(self._active_handles):
                handle.thread.quit()
                if not handle.thread.wait(3000):
                    stuck.append(handle)
            if stuck:
                # 线程还活着就销毁窗口，等于让进程直接 abort
                self._chat_view.append_system(tr("ui.main_window.MainWindow.closeEvent.1"))
                event.ignore()
                return
            for handle in list(self._active_handles):
                self._release_handle(handle)

        # 关窗前把当前会话存下来，下次启动能接着看
        # MCP server 是子进程：不主动断开会残留在系统里
        self._mcp.close_all()
        self._prompt_input.clear_approval()
        self._save_active_session()
        self._settings.geometry = self.saveGeometry()
        self._settings.sync()
        super().closeEvent(event)

    # ---- MCP ----
    def _refresh_mcp_picker(self, statuses: list | None = None) -> None:
        """把配置与连接状态灌进顶栏下拉；不传 statuses 就取现有的。"""
        configs = McpServerStore.loads(self._settings.mcp_servers_json)
        self._mcp_picker.set_servers(
            configs, statuses if statuses is not None else self._mcp.statuses
        )

    @pyqtSlot(str, bool)
    def _on_mcp_toggled(self, server_id: str, enabled: bool) -> None:
        """顶栏里开关某个 server：只改配置里的 enabled，再按需重连。"""
        configs = McpServerStore.loads(self._settings.mcp_servers_json)
        target = next((config for config in configs if config.id == server_id), None)
        if target is None or target.enabled == enabled:
            return
        target.enabled = enabled
        self._settings.mcp_servers_json = McpServerStore.dumps(configs)
        self._settings.sync()
        self._reload_mcp()

    def _start_mcp(self) -> None:
        """按配置在后台建立连接。connect_all 内部会先关掉旧连接。"""
        if self._mcp_handle is not None:
            # 上一轮还没结束：记下来，等它 finished 再按新配置重连
            self._mcp_dirty = True
            return
        configs = McpServerStore.loads(self._settings.mcp_servers_json)
        # 没配置且没有旧连接：不必为一次空连接起线程
        if not configs and not self._mcp.tools:
            return
        if any(config.enabled for config in configs):
            self.statusBar().showMessage(tr("ui.main_window.MainWindow._start_mcp.1"))
        handle = run_in_thread(self._mcp.connect_all, configs)
        self._mcp_handle = handle
        handle.worker.result.connect(self._on_mcp_ready)
        handle.worker.failed.connect(self._on_mcp_failed)
        handle.thread.finished.connect(self._on_mcp_finished)

    @pyqtSlot(object)
    def _on_mcp_ready(self, statuses: list) -> None:
        self._refresh_mcp_picker(statuses)
        connected = [status for status in statuses if status.connected]
        if connected:
            self.statusBar().showMessage(
                tr("ui.main_window.MainWindow._on_mcp_ready.1", len(connected), len(self._mcp.tools)),
                5000,
            )
            return
        failed = [s for s in statuses if s.error and s.error != DISABLED_ERROR]
        if failed:
            self.statusBar().showMessage(
                tr("ui.main_window.MainWindow._on_mcp_ready.3", len(failed)), 8000
            )

    @pyqtSlot(str)
    def _on_mcp_failed(self, message: str) -> None:
        self._refresh_mcp_picker()
        self.statusBar().showMessage(tr("ui.main_window.MainWindow._on_mcp_failed.1", message), 8000)

    @pyqtSlot()
    def _on_mcp_finished(self) -> None:
        handle = self._mcp_handle
        self._mcp_handle = None
        if handle is not None:
            release_handle(handle)
        if self._mcp_dirty:
            self._mcp_dirty = False
            self._start_mcp()
            return
        # 一轮连接收尾：把「未连接」换成真实结果
        self._refresh_mcp_picker()

    def _reload_mcp(self) -> None:
        """设置里改过 server 配置：按新配置重建连接。

        任务正在跑时先挂起：重连会清空工具清单，正在执行的那一轮会立刻
        拿到「未连接」。等这一轮结束再补上。
        """
        if self._mcp_handle is not None or self._active_handles:
            self._mcp_dirty = True
            return
        self._start_mcp()

    # ---- 提交任务 ----
    @pyqtSlot(str)
    def _on_submit(self, text: str) -> None:
        """手动发送：参数取输入框当前档位。"""
        task = text.strip()
        if not task:
            return
        if self._prompt_input.queue_locked():
            # 输入框已经置灰，这里只是兜底：能触发发送的入口不止按钮一个
            self._chat_view.append_system(tr("ui.main_window.MainWindow._on_submit.1"))
            return
        started = self._start_task(
            task,
            mode=self._prompt_input.mode(),
            effort=self._prompt_input.effort(),
            permission=self._prompt_input.permission(),
            effort_label=self._prompt_input.effort_label(),
        )
        # 只有手动发送才清输入框：队列推进不能把用户正在写的草稿一起删掉
        if started:
            self._prompt_input.clear()

    def _start_task(
        self,
        task: str,
        *,
        mode: str,
        effort: str,
        permission: str,
        effort_label: str = "",
    ) -> bool:
        """起一轮任务，返回是否真的启动。

        手动发送与队列推进共用这一条路，区别只在参数来源：输入框的当前
        档位，还是队列任务自己记下的快照。
        """
        config = self._manager.active_config
        if config is None:
            self._chat_view.append_system(tr("ui.main_window.MainWindow._start_task.1"))
            return False
        # 用户显式勾选的 skill 正文直接进 system prompt：不进会话历史，
        # 也不占 use_skill 的单轮配额（同一批名字会传给工具表去重）。
        selected_names, auto_matched = self._resolve_selected_skills(task)
        bodies, active_skills = self._skills.selected_text(selected_names)
        preloaded = {skill.name for skill in active_skills}
        # 每轮新建：allowed-tools 的免审批效果只在本轮生效，既不写进会话，
        # 也不影响下一轮。granted 本身是设置页里的持久信任开关（默认全关）。
        policy = SkillPolicy(granted_ids=parse_granted(self._settings.granted_skills_json))
        # Plan 模式一律不注入 MCP 工具：协议里的 readOnlyHint 只是提示，
        # 不能拿它当「只读」的依据。外部工具可能改文件，也绕过路径沙箱。
        mcp_tools = build_mcp_tools(self._mcp, plan_mode=(mode == "plan"))
        # skill 的加载/读取工具只读免审批，Plan 模式可见；脚本工具需审批，
        # Workspace(read_only=True) 会自动剔除它。
        skill_tools = self._skills.build_tools(
            preloaded=preloaded,
            on_activate=policy.activate,
            workspace_root=self._workspace_root,
        )
        extra_tools = [*mcp_tools, *skill_tools]
        try:
            # 先建一份完整工具表，让策略拿到本轮全部工具名（含 MCP 与 skill 工具），
            # 才能把 mcp__<server>__* 展开成具体名字；再按 disallowed-tools 的
            # 裁剪结果重建一份。两次构造只创建 Tool 对象，没有副作用。
            probe = Workspace(
                self._workspace_root,
                read_only=(mode == "plan"),
                extra_tools=extra_tools,
            )
            policy.set_available(tool.name for tool in probe.tools())
            policy.activate_many(active_skills)
            workspace = Workspace(
                self._workspace_root,
                read_only=(mode == "plan"),
                extra_tools=extra_tools,
                allowed_tool_names=policy.allowed_tool_names(),
            )
        except ValueError as exc:
            self._chat_view.append_system(tr("ui.main_window.MainWindow._start_task.2", exc))
            return False

        try:
            model = self._manager.build_model(config, effort=effort)
        except ValueError as exc:
            self._chat_view.append_system(tr("ui.main_window.MainWindow._start_task.3", exc))
            return False

        if self._active_handles:
            self._chat_view.append_system(tr("ui.main_window.MainWindow._start_task.4"))
            return False

        mark = self._chat_view.append_message("user", task)
        self._prompt_list.add_prompt(task, mark)
        # 显式加载不产生工具调用步骤行，补一条系统行让用户确认它确实生效了
        if active_skills:
            origin = tr("ui.main_window.MainWindow._start_task.5") if auto_matched else tr("ui.main_window.MainWindow._start_task.6")
            self._chat_view.append_system(
                tr("ui.main_window.MainWindow._start_task.7", origin)
                + tr("punctuation.list_sep").join(s.name for s in active_skills)
                + (tr("ui.main_window.MainWindow._start_task.8") if auto_matched else "")
            )
        dropped = [name for name in selected_names if name not in preloaded]
        if dropped:
            self._chat_view.append_system(
                tr("ui.main_window.MainWindow._start_task.9")
                + tr("punctuation.list_sep").join(dropped)
            )
        if policy.note:
            self._chat_view.append_system(tr("ui.main_window.MainWindow._start_task.10") + policy.note)
        if self._rules.enabled:
            project_names = [
                r.name for r in self._rules.enabled if r.scope == SCOPE_PROJECT
            ]
            user_names = [
                r.name for r in self._rules.enabled if r.scope == SCOPE_USER
            ]
            parts = []
            if project_names:
                parts.append(tr("ui.main_window.MainWindow._start_task.11") + tr("punctuation.list_sep").join(project_names))
            if user_names:
                parts.append(tr("ui.main_window.MainWindow._start_task.12") + tr("punctuation.list_sep").join(user_names))
            self._chat_view.append_system(tr("ui.main_window.MainWindow._start_task.13") + tr("punctuation.semicolon").join(parts))
        # 立刻存档：标题跟着第一条消息定下来，任务中途崩掉也不至于丢掉提问
        self._save_active_session()
        self._files_changed = False
        # 新一轮从 0 起算，免得标签上一直挂着上一轮的数字
        session = self._active_session()
        self._prompt_input.set_token_usage(
            0, 0, session_in=session.tokens_in, session_out=session.tokens_out
        )
        self._prompt_input.set_running(True)
        # 本轮工具表已经绑定：禁用右侧勾选，避免界面看起来即时生效
        self._skill_panel.set_checks_enabled(False)
        # 队列任务的强度标签读不到输入框（那时它可能是禁用的），用快照拼
        weight = effort_label or (effort_text(effort) if effort else "")
        detail = mode if not weight else tr("ui.main_window.MainWindow._start_task.14", mode, weight)
        if permission == "full":
            detail += tr("ui.main_window.MainWindow._start_task.15")
        self.statusBar().showMessage(tr("ui.main_window.MainWindow._start_task.16", config.name, detail))

        bridge = AgentBridge(self)
        bridge.agent_event.connect(self._on_agent_event)
        # 审批请求从工作线程发出，队列投递回界面线程铺确认卡
        bridge.approval_requested.connect(self._on_approval_requested)
        bridge.approval_expired.connect(self._on_approval_expired)
        # 完全访问直接换掉审批通道：runtime 的 _ask 根本不会被调用，
        # 比在每处 requires_approval 上加分支更彻底，也不会漏掉将来新增的工具。
        approval = AutoApprove() if permission == "full" else bridge
        runtime = AgentRuntime(
            model,
            workspace,
            approval,
            mode=mode,
            context_window=config.context_window,
            skill_catalog=self._skills.catalog_text(exclude=preloaded),
            selected_skill_bodies=bodies,
            skill_policy=policy,
            project_rules=self._rules.rules_text(),
        )
        self._bridge = bridge
        self._runtime = runtime

        handle = run_in_thread(runtime.run, task, list(self._history), bridge.agent_event.emit)
        self._active_handles.append(handle)
        # 把 runtime 一起传给回调：本轮的文件改动清单由它结算，别依赖 self._runtime
        handle.worker.result.connect(
            lambda messages: self._on_run_done(messages, handle, runtime)
        )
        handle.worker.failed.connect(
            lambda message: self._on_run_failed(message, handle, runtime)
        )
        # 线程生命周期归界面管：只有 finished 之后才允许释放句柄，
        # 提前释放会让 PyQt 销毁运行中的 QThread，进程直接崩掉。
        handle.thread.finished.connect(self._on_thread_finished)
        # 在会话列表里标出正在跑的是哪一轮
        self._session_list.set_running(self._active_session_id)
        return True

    # ---- 审批 ----
    @pyqtSlot(str)
    def _on_permission_changed(self, mode: str) -> None:
        """权限档位变化：只做界面反馈，不落盘。

        完全访问跳过全部确认卡，属于高风险状态，不应该被下一次启动无声继承；
        重启后一律回到「默认权限」，用户要开就再明确开一次。
        """
        if mode == "full":
            self.statusBar().showMessage(
                tr("ui.main_window.MainWindow._on_permission_changed.1"), 8000
            )
        else:
            self.statusBar().showMessage(
                tr("ui.main_window.MainWindow._on_permission_changed.2"), 8000
            )

    @pyqtSlot(object)
    def _on_approval_requested(self, request: ApprovalRequest) -> None:
        """把待确认的调用摆到输入区，任务线程继续在后台等着。"""
        # 任务在后台跑，用户可能没盯着屏幕：先响一声，任务栏按钮也跟着闪
        sound.play_confirmation()
        attention.flash(self)
        self._prompt_input.show_approval(request)
        self._fit_input_pane()
        self.statusBar().showMessage(tr("ui.main_window.MainWindow._on_approval_requested.1", request.tool))

    @pyqtSlot(str, object)
    def _on_approval_resolved(self, request_id: str, decision: ApprovalDecision) -> None:
        """用户在确认卡上点了「允许执行」或「拒绝」。"""
        if self._bridge is not None:
            self._bridge.resolve(request_id, decision)
        self._restore_input_pane()
        self.statusBar().showMessage(tr("ui.main_window.MainWindow._on_approval_resolved.1") if decision.allowed else tr("ui.main_window.MainWindow._on_approval_resolved.2"))

    @pyqtSlot(str, str)
    def _on_approval_expired(self, request_id: str, reason: str) -> None:
        """请求已失效（超时或任务被中止）：收起卡片，别让界面停在旧请求上。"""
        # 卡片都没了，闪烁也没了意义，别让任务栏继续招人
        attention.stop(self)
        self._prompt_input.clear_approval(request_id)
        self._restore_input_pane()
        self.statusBar().showMessage(reason)
        if reason == APPROVAL_TIMEOUT_REASON:
            self._chat_view.append_system(tr("ui.main_window.MainWindow._on_approval_expired.2"))

    def _fit_input_pane(self) -> None:
        """让输入区刚好容下确认卡：展开 / 收起参数时按新高度重排一次。"""
        sizes = self._main_splitter.sizes()
        if len(sizes) != 2:
            return
        if self._input_sizes is None:
            self._input_sizes = sizes
        total = sum(sizes)
        self._prompt_input.updateGeometry()
        # 只加确认卡本身的高度，输入框仍是用户拖出来的大小
        base = self._input_sizes[1]
        target = base + self._prompt_input.approval_height()
        # 无论如何给对话区留一点位置，否则确认卡会把它挤没
        target = min(target, max(140, total - 200))
        target = max(target, 140)
        self._main_splitter.setSizes([max(total - target, 120), target])

    def _restore_input_pane(self) -> None:
        """确认结束后把上下分栏还给用户原来的比例。"""
        if self._input_sizes is None:
            return
        sizes = self._input_sizes
        self._input_sizes = None
        self._main_splitter.setSizes(sizes)

    @pyqtSlot(object)
    def _on_agent_event(self, event: AgentEvent) -> None:
        """把 runtime 事件渲染成步骤流。"""
        kind = event.kind
        if kind == E.STEP:
            self._chat_view.append_step(tr("ui.main_window.MainWindow._on_agent_event.1", event.step))
            self.statusBar().showMessage(tr("ui.main_window.MainWindow._on_agent_event.2", event.step))
        elif kind == E.THOUGHT:
            self._chat_view.append_step("", event.text, "muted")
        elif kind == E.TOOL_CALL:
            summary = summarize_call(event.tool, event.args)
            self._chat_view.append_step(f"▸ {event.tool}  {summary}", tone="info")
            self.statusBar().showMessage(tr("ui.main_window.MainWindow._on_agent_event.3", event.tool))
        elif kind == E.TOOL_RESULT:
            mark = "→" if event.ok else "✗"
            tone = "ok" if event.ok else "bad"
            self._chat_view.append_step(f"{mark} {event.tool}", event.text, tone)
            self.statusBar().showMessage(tr("ui.main_window.MainWindow._on_agent_event.4", event.tool))
            # 一个任务里可能改很多次；只记标记，任务结束再统一刷新一次
            # MCP 工具可能改文件：保守地一并刷新文件树
            if event.ok and (
                event.tool in _MUTATING_TOOLS or event.tool.startswith("mcp__")
            ):
                self._files_changed = True
        elif kind == E.DENIED:
            self._chat_view.append_step(tr("ui.main_window.MainWindow._on_agent_event.5", event.tool), event.text, "bad")
            self.statusBar().showMessage(tr("ui.main_window.MainWindow._on_agent_event.6"))
        elif kind == E.CONTEXT:
            self._prompt_input.set_context_usage(event.used_tokens, event.window_tokens)
        elif kind == E.USAGE:
            session = self._active_session()
            self._prompt_input.set_token_usage(
                event.input_tokens,
                event.output_tokens,
                session_in=session.tokens_in + event.input_tokens,
                session_out=session.tokens_out + event.output_tokens,
                approximate=event.approximate,
            )
        elif kind == E.DONE:
            self._chat_view.append_message("assistant", event.text)
            self.statusBar().showMessage(tr("ui.main_window.MainWindow._on_agent_event.7"))
        elif kind == E.ERROR:
            self._chat_view.append_system(event.text)
            self.statusBar().showMessage(tr("ui.main_window.MainWindow._on_agent_event.8"))

    def _on_run_done(self, messages: list[BaseMessage], handle, runtime=None) -> None:
        self._history = trim_history(list(messages))
        self._refresh_tree_if_changed()
        self._append_changes(runtime)
        self._record_usage(runtime)
        self._save_active_session()
        self._finish_task(tr("ui.main_window.MainWindow._on_run_done.1"))
        # 提示音 + 任务栏闪烁：任务跑完时提醒你回来看结果
        sound.play_completion()
        attention.flash(self)

    def _on_run_failed(self, message: str, handle, runtime=None) -> None:
        # 出错就停队列：后面的任务大概率踩同一个坑，连着跑只是连着失败
        paused = self._pause_queue(tr("ui.main_window.MainWindow._on_run_failed.1"))
        self._chat_view.append_system(tr("ui.main_window.MainWindow._on_run_failed.2", message))
        self._refresh_tree_if_changed()
        self._append_changes(runtime)
        self._record_usage(runtime)
        self._save_active_session()
        self._finish_task(tr("ui.main_window.MainWindow._on_run_failed.3"))
        # 收尾文案会覆盖状态栏：暂停提示比「出错」更要紧，补回来
        if paused:
            self.statusBar().showMessage(paused, 10000)
        # 任务被错误打断，同样要招手：用户可能正等着它跑完
        attention.flash(self)

    def _record_usage(self, runtime=None) -> None:
        """把这一轮的模型用量并进会话：累计加一遍，另存一份「最近一轮」。"""
        source = runtime if runtime is not None else self._runtime
        usage = source.usage if source is not None else None
        if usage is None or not usage.total:
            return
        session = self._active_session()
        session.tokens_in += usage.input_tokens
        session.tokens_out += usage.output_tokens
        session.last_tokens_in = usage.input_tokens
        session.last_tokens_out = usage.output_tokens
        self._prompt_input.set_token_usage(
            usage.input_tokens,
            usage.output_tokens,
            session_in=session.tokens_in,
            session_out=session.tokens_out,
            approximate=usage.approximate,
        )

    def _append_changes(self, runtime=None) -> None:
        """把本轮改动过的文件列在对话的最后；整轮没动过文件就什么都不加。"""
        source = runtime if runtime is not None else self._runtime
        changes = source.changes if source is not None else []
        if changes:
            self._chat_view.append_changes(changes)

    def _refresh_tree_if_changed(self) -> None:
        """只有 agent 真的改过文件才重建文件树，纯读任务不动它。"""
        if not self._files_changed:
            return
        self._files_changed = False
        self._file_tree.refresh()

    def _on_stop(self) -> None:
        if self._runtime is None:
            return
        # 停止 = 整条队列也停下：用户点这一下指望的是刹车，不是跳过这一个继续跑
        paused = self._pause_queue(tr("ui.main_window.MainWindow._on_stop.1"))
        # 正卡在确认上的话，先按拒绝放行，否则线程要一直等到超时才动
        request_id = self._prompt_input.pending_request_id()
        if request_id and self._bridge is not None:
            self._bridge.resolve(
                request_id, ApprovalDecision(allowed=False, reason=tr("ui.main_window.MainWindow._on_stop.2"))
            )
            self._prompt_input.clear_approval(request_id)
            self._restore_input_pane()
        self._runtime.cancel()
        self.statusBar().showMessage(
            tr("ui.main_window.MainWindow._on_stop.3", paused) if paused else tr("ui.main_window.MainWindow._on_stop.4")
        )

    def _finish_task(self, status: str) -> None:
        """只复位界面状态；句柄要等线程真正结束再由 _on_thread_finished 释放。"""
        self._prompt_input.clear_approval()
        self._restore_input_pane()
        self._prompt_input.set_running(False)
        # 队列还要接着跑下一轮时，Skills 勾选保持禁用：本轮工具表已经绑定
        self._skill_panel.set_checks_enabled(not self._active_session().queue_enabled)
        self._session_list.set_running(None)
        self.statusBar().showMessage(status)

    @pyqtSlot(str)
    def _jump_to_prompt(self, mark: str) -> None:
        """把对话区滚动到该提示词的消息处并高亮。"""
        self._chat_view.scroll_to_mark(mark)

    @pyqtSlot()
    def _on_thread_finished(self) -> None:
        thread = self.sender()
        for handle in list(self._active_handles):
            try:
                matched = handle.thread is thread
            except RuntimeError:
                matched = False
            if matched:
                self._release_handle(handle)
                break
        # 这一轮真的收尾了：队列空闲，接着发队首（未启用就什么也不做）
        self._pump_task_queue()
        # 任务期间改过 MCP 配置：现在没人用工具清单了，补上重连
        if self._mcp_dirty and not self._active_handles and self._mcp_handle is None:
            self._mcp_dirty = False
            self._start_mcp()

    def _release_handle(self, handle) -> None:
        if handle in self._active_handles:
            self._active_handles.remove(handle)
        release_handle(handle)
        if not self._active_handles:
            self._runtime = None
            self._bridge = None

    # ---- 菜单动作 ----
    def _clear_history(self) -> None:
        if self._active_handles:
            self._chat_view.append_system(tr("ui.main_window.MainWindow._clear_history.1"))
            return
        self._history.clear()
        self._prompt_list.clear_prompts()
        self._prompt_input.reset_context()
        self._prompt_input.clear_skill_selection()
        # 清空对话等于回到这一轮的初始状态：会话级排除也一并复位
        self._session_excluded.pop(self._active_session_id, None)
        self._skill_panel.set_excluded(())
        self._apply_skill_exclusion(())
        self._chat_view.clear_history()
        # 内容清空了，标题也要跟着回到默认值；用量归零，下一轮重新累计
        session = self._active_session()
        session.title = DEFAULT_TITLE
        session.entries = []
        session.set_history([])
        session.tokens_in = session.tokens_out = 0
        session.last_tokens_in = session.last_tokens_out = 0
        self._prompt_input.set_token_usage(0, 0, session_in=0, session_out=0)
        self._sync_session_list()
        self._save_store()

    def _open_settings(self, initial_page: str = "") -> None:
        before = self._settings.mcp_servers_json
        dialog = SettingsDialog(
            self._manager,
            self._mcp,
            self._settings,
            self,
            registry=self._skills,
            initial_page=initial_page,
            rules_registry=self._rules,
        )
        # 模态对话框有自己的事件循环，watcher 信号仍会投递：让设置页跟着目录
        # 变化刷新，同时保留用户尚未提交的勾选。
        self._skills_watcher.changed.connect(dialog.refresh_skills)
        self._rules_watcher.changed.connect(dialog.refresh_rules)
        try:
            dialog.exec()
        finally:
            for watcher, slot in (
                (self._skills_watcher, dialog.refresh_skills),
                (self._rules_watcher, dialog.refresh_rules),
            ):
                try:
                    watcher.changed.disconnect(slot)
                except TypeError:
                    pass
        self._refresh_providers()
        # 启停状态或目录内容可能变了：同步一次，下一轮任务即用新清单
        self._skills.refresh(
            disabled=parse_disabled(self._settings.disabled_skills_json)
        )
        self._sync_skills()
        self._rules.refresh(
            disabled=parse_disabled_rules(self._settings.disabled_rules_json)
        )
        # 先按现有状态刷新顶栏，再决定要不要重连：重连线程会清空状态表，
        # 反过来的顺序等于在别的线程改状态时去读它
        self._refresh_mcp_picker()
        # 配置动过就按新配置重连；没动就别白折腾一遍 server
        if self._settings.mcp_servers_json != before:
            self._reload_mcp()

    def _open_mcp_settings(self) -> None:
        """顶栏下拉里的「配置 MCP Server…」：直接落在设置的第二页。"""
        self._open_settings("mcp")

    def _show_about(self) -> None:
        QMessageBox.about(
            self,
            tr("ui.main_window.MainWindow._show_about.1"),
            tr("ui.main_window.MainWindow._show_about.2", APP_NAME, APP_VERSION),
        )
