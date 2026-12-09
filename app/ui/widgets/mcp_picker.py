"""顶栏的 MCP Server 下拉：查看连接状态、逐个开关。

与 ``SkillPicker`` 同一套做法（``QWidgetAction`` 包一个 ``QListWidget``），
因为 checkable ``QAction`` 每勾一次都会收起菜单，连开几个 server 要反复点开。

数据有两个来源：配置决定勾不勾，主 manager 的连接状态决定右侧那句说明。
勾选只改配置、不在这里连接——真正的重连由主窗口按需重建，免得一个正在
跑任务的窗口被同步的网络动作卡住。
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

from app.mcp import McpServerConfig, McpServerStatus

# 列表项右侧的状态说明。具体的报错文本放 tooltip，免得把下拉撑得过宽。
STATUS_DISABLED = "已禁用"
STATUS_PENDING = "未连接"
STATUS_FAILED = "连接失败"
# manager 给禁用 server 填的 error 文本，与上面的常量同值，比对时用得到
_DISABLED_ERROR = STATUS_DISABLED


class McpPicker(QPushButton):
    """按钮文字是「已连接数 / 总数」；菜单里是可逐个开关的 server 列表。"""

    server_toggled = pyqtSignal(str, bool)
    manage_requested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._configs: list[McpServerConfig] = []
        self._statuses: dict[str, McpServerStatus] = {}
        # 上一次渲染的内容指纹：内容没变就不重建，免得点开着的菜单被刷新。
        # None 表示还没渲染过——空列表也要走一次，才有那句占位提示。
        self._signature: tuple[tuple[str, bool, str], ...] | None = None

        self._menu = QMenu(self)
        self._list = QListWidget(self._menu)
        self._list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._list.setMinimumWidth(300)
        self._holder = QWidgetAction(self._menu)
        self._holder.setDefaultWidget(self._list)
        self._menu.addAction(self._holder)
        self._manage_action = self._menu.addAction("配置 MCP Server…")
        self._manage_action.triggered.connect(self.manage_requested)
        self.setMenu(self._menu)
        self._list.itemChanged.connect(self._on_item_changed)
        self._update_label()

    # ---- 对外接口 ----
    def set_servers(
        self,
        configs: list[McpServerConfig],
        statuses: list[McpServerStatus],
    ) -> None:
        """灌入配置与最新连接状态。"""
        self._configs = list(configs)
        self._statuses = {status.config.id: status for status in statuses}
        signature = self._make_signature()
        if signature != self._signature:
            self._signature = signature
            self._rebuild()
        self._update_label()

    # ---- 内部 ----
    def _make_signature(self) -> tuple[tuple[str, bool, str], ...]:
        return tuple(
            (config.id, config.enabled, self._status_text(config))
            for config in self._configs
        )

    def _status_text(self, config: McpServerConfig) -> str:
        if not config.enabled:
            return STATUS_DISABLED
        status = self._statuses.get(config.id)
        if status is None:
            return STATUS_PENDING
        if status.connected:
            return f"{len(status.tools)} 个工具"
        if status.error:
            return STATUS_FAILED
        return STATUS_PENDING

    def _tooltip(self, config: McpServerConfig) -> str:
        lines = [config.label]
        if config.is_http:
            lines.append("传输方式：HTTP")
            lines.append(f"地址：{config.url}")
        else:
            lines.append("传输方式：本机子进程（stdio）")
            command = " ".join([config.command, *config.args]).strip()
            lines.append(f"命令：{command}")
        if not config.enabled:
            lines.append("当前已关闭：不连接，也不向模型提供工具")
        else:
            status = self._statuses.get(config.id)
            if status is not None and status.connected:
                lines.append(f"已连接，{len(status.tools)} 个工具可用")
            elif status is not None and status.error and status.error != _DISABLED_ERROR:
                lines.append(f"连接失败：{status.error}")
            else:
                lines.append("尚未连接")
        return "\n".join(lines)

    def _rebuild(self) -> None:
        self._list.blockSignals(True)
        self._list.clear()
        if not self._configs:
            empty = QListWidgetItem("还没有配置 MCP Server")
            empty.setFlags(Qt.ItemFlag.NoItemFlags)
            self._list.addItem(empty)
        for config in self._configs:
            item = QListWidgetItem(f"{config.label}  ·  {self._status_text(config)}")
            item.setData(Qt.ItemDataRole.UserRole, config.id)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked if config.enabled else Qt.CheckState.Unchecked
            )
            item.setToolTip(self._tooltip(config))
            self._list.addItem(item)
        self._list.blockSignals(False)
        self._fit_list_height()

    def _fit_list_height(self) -> None:
        """按行数定高：两三个 server 时别留一大片空白，超过 8 行才滚动。"""
        rows = max(1, self._list.count())
        row_height = self._list.sizeHintForRow(0)
        if row_height <= 0:
            row_height = 24
        visible = min(rows, 8)
        self._list.setFixedHeight(
            visible * row_height + 2 * self._list.frameWidth() + 8
        )

    def _update_label(self) -> None:
        total = len(self._configs)
        if not total:
            self.setText("MCP")
            self.setToolTip("还没有配置 MCP Server\n点开可去设置里添加")
            return
        connected = sum(
            1
            for config in self._configs
            if config.enabled
            and (status := self._statuses.get(config.id)) is not None
            and status.connected
        )
        self.setText(f"MCP {connected}/{total}")
        self.setToolTip(
            f"已连接 {connected} / 共 {total} 个 MCP Server\n"
            "点开可逐个开关：关闭的 server 不连接，也不向模型提供工具。"
        )

    def _on_item_changed(self, item: QListWidgetItem) -> None:
        config_id = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not config_id:
            return
        enabled = item.checkState() == Qt.CheckState.Checked
        config = next((c for c in self._configs if c.id == config_id), None)
        if config is None or config.enabled == enabled:
            return
        config.enabled = enabled
        # 旧状态对新开关已经不可信（可能有「已禁用」或上一轮的连接信息）
        self._statuses.pop(config_id, None)
        # 就地刷新这一项：整表重建会销毁正在发信号的 item
        hint = STATUS_PENDING if enabled else STATUS_DISABLED
        item.setText(f"{config.label}  ·  {hint}")
        item.setToolTip(self._tooltip(config))
        self._signature = self._make_signature()
        self._update_label()
        self.server_toggled.emit(config_id, enabled)
