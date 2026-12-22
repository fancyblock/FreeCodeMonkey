"""基于 QSettings 的持久化配置。

配置项以属性形式暴露，调用方无需记忆底层键名。
配置写入用户级位置（注册表 / ini），无需关心路径。
"""

from __future__ import annotations

import json

from PyQt6.QtCore import QByteArray, QSettings

from app.constants import APP_NAME, APP_ORG, THEME_MODES, THEME_SYSTEM
from app.i18n import DEFAULT_LOCALE, SUPPORTED_LOCALE_CODES, normalize_locale


class Settings:
    """应用配置的读写门面。"""

    def __init__(self, qsettings: QSettings | None = None) -> None:
        self._q = qsettings if qsettings is not None else QSettings(APP_ORG, APP_NAME)

    # ---- Provider 管理 ----
    @property
    def providers_json(self) -> str:
        """已保存的 provider 列表（JSON 字符串）。"""
        return self._q.value("llm/providers_json", "[]", str)

    @providers_json.setter
    def providers_json(self, value: str) -> None:
        self._q.setValue("llm/providers_json", value)

    @property
    def active_provider_id(self) -> str:
        """当前选中的 provider ID。"""
        return self._q.value("llm/active_provider_id", "", str)

    @active_provider_id.setter
    def active_provider_id(self, value: str) -> None:
        self._q.setValue("llm/active_provider_id", value)

    # ---- MCP server ----
    @property
    def mcp_servers_json(self) -> str:
        """已保存的 MCP server 列表（JSON 字符串）。"""
        return self._q.value("mcp/servers_json", "[]", str)

    @mcp_servers_json.setter
    def mcp_servers_json(self, value: str) -> None:
        self._q.setValue("mcp/servers_json", value)

    # ---- Skills ----
    @property
    def disabled_skills_json(self) -> str:
        """停用的 skill id 列表（JSON 字符串），形如 ["workspace:foo"]。"""
        return self._q.value("skills/disabled_json", "[]", str)

    @disabled_skills_json.setter
    def disabled_skills_json(self, value: str) -> None:
        self._q.setValue("skills/disabled_json", value)

    @property
    def skills_auto_match(self) -> bool:
        """提交任务时是否按关键词自动预选 skill；默认关，避免误触发。"""
        return bool(self._q.value("skills/auto_match_enabled", False, bool))

    @skills_auto_match.setter
    def skills_auto_match(self, value: bool) -> None:
        self._q.setValue("skills/auto_match_enabled", bool(value))

    @property
    def granted_skills_json(self) -> str:
        """用户信任其 allowed-tools 的 skill id 列表（JSON 字符串）。

        这是持久的信任开关，默认空；「预授权仅本轮有效」由每轮重新构造的
        SkillPolicy 保证，与本开关是否常驻无关。
        """
        return self._q.value("skills/granted_json", "[]", str)

    @granted_skills_json.setter
    def granted_skills_json(self, value: str) -> None:
        self._q.setValue("skills/granted_json", value)

    # ---- 项目规则 ----
    @property
    def disabled_rules_json(self) -> str:
        """停用的项目规则名列表（JSON 字符串），形如 ["legacy"]。

        规则文件本身在工作区 ``.free-code-monkey/rules/`` 里，这里只记用户
        在本机停用了哪些；停用不改动规则文件。
        """
        return self._q.value("rules/disabled_json", "[]", str)

    @disabled_rules_json.setter
    def disabled_rules_json(self, value: str) -> None:
        self._q.setValue("rules/disabled_json", value)

    # ---- Agent 工作区 ----
    @property
    def workspace_root(self) -> str:
        """agent 可操作的项目根目录。"""
        return self._q.value("agent/workspace_root", "", str)

    @workspace_root.setter
    def workspace_root(self, value: str) -> None:
        self._q.setValue("agent/workspace_root", value)

    @property
    def workspace_history(self) -> list[str]:
        """最近使用过的工作目录，最近的排在前面。"""
        raw = self._q.value("agent/workspace_history_json", "[]", str)
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        return [item for item in data if isinstance(item, str) and item.strip()]

    @workspace_history.setter
    def workspace_history(self, value: list[str]) -> None:
        self._q.setValue(
            "agent/workspace_history_json",
            json.dumps(list(value), ensure_ascii=False),
        )

    # ---- 语言 ----
    @property
    def locale(self) -> str:
        """界面语言标识（如 zh-CN / en-US）；非法值回落到默认语言。"""
        value = normalize_locale(self._q.value("ui/locale", DEFAULT_LOCALE, str))
        return value if value in SUPPORTED_LOCALE_CODES else DEFAULT_LOCALE

    @locale.setter
    def locale(self, value: str) -> None:
        normalized = normalize_locale(value)
        self._q.setValue(
            "ui/locale",
            normalized if normalized in SUPPORTED_LOCALE_CODES else DEFAULT_LOCALE,
        )

    # ---- 外观 ----
    @property
    def theme_mode(self) -> str:
        """主题模式：light / dark / system；非法值回落到跟随系统。"""
        value = self._q.value("ui/theme_mode", THEME_SYSTEM, str)
        return value if value in THEME_MODES else THEME_SYSTEM

    @theme_mode.setter
    def theme_mode(self, value: str) -> None:
        self._q.setValue(
            "ui/theme_mode", value if value in THEME_MODES else THEME_SYSTEM
        )

    # ---- 窗口状态 ----
    @property
    def geometry(self) -> QByteArray | None:
        value = self._q.value("ui/geometry")
        return value if isinstance(value, QByteArray) else None

    @geometry.setter
    def geometry(self, value: QByteArray) -> None:
        self._q.setValue("ui/geometry", value)

    def sync(self) -> None:
        """立即落盘。"""
        self._q.sync()
