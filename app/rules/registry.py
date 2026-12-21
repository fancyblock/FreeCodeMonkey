"""规则注册表：扫描项目级与用户级全局规则、停用过滤与 system prompt 段落生成。

不依赖 Qt：停用名单用字符串集合表示，JSON 编解码在这里提供，Settings 只存
一个字符串（``rules/disabled_json``）。规则来源分两层：

- 项目级：工作区 ``.free-code-monkey/rules/*.md``，随项目走；
- 全局：用户级应用数据目录的 ``rules/*.md``，对所有工作区生效。

同名规则以项目级为准（覆盖全局规则，被覆盖的全局规则不加载）。每条启用的规则
都是常驻规则，每轮任务开始时拼进 system prompt：先「项目规则」、后「全局规则」，
不占工具表、不进会话历史。总条数与总字符都有上限，超出的部分不加载并在段落里
说明，避免把上下文预算吃光。
"""

from __future__ import annotations

import json
from pathlib import Path

from app.constants import STORE_DIR_NAME

from .loader import (
    MAX_RULES_CHARS,
    RULES_DIR_NAME,
    SCOPE_PROJECT,
    SCOPE_USER,
    Rule,
    RuleIssue,
    default_user_rules_dir,
    discover_rules,
    workspace_rules_dir,
)

MAX_RULES = 50  # 最多加载多少条启用规则；超出部分不加载并在段落里说明

RULES_HEADER = (
    "# 项目规则\n\n"
    f"以下规则来自项目目录 `{STORE_DIR_NAME}/{RULES_DIR_NAME}/`，是本项目的约定，必须遵守；"
    "与当轮用户指令冲突时，以用户指令为准。"
)
GLOBAL_RULES_HEADER = (
    "# 全局规则\n\n"
    "以下是用户级全局规则，对所有工作区生效，必须遵守；"
    "与项目规则或当轮用户指令冲突时，以项目规则和用户指令为准。"
)


def parse_disabled(raw: str) -> set[str]:
    """QSettings 里的停用规则名列表；脏数据一律跳过。"""
    if not raw:
        return set()
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return set()
    if not isinstance(data, list):
        return set()
    return {item for item in data if isinstance(item, str) and item.strip()}


def dump_disabled(names: set[str] | list[str]) -> str:
    return json.dumps(sorted(set(names)), ensure_ascii=False)


class RuleRegistry:
    """一次扫描的结果。工作区切换或设置页改动后调用 ``refresh()``。"""

    def __init__(
        self,
        workspace_root: Path | str,
        user_dir: Path | str | None = None,
        disabled: set[str] | None = None,
    ) -> None:
        self._workspace_root = Path(workspace_root)
        self._user_dir = (
            Path(user_dir) if user_dir is not None else default_user_rules_dir()
        )
        self._disabled = set(disabled or ())
        self._project_rules: list[Rule] = []
        self._user_rules: list[Rule] = []
        self._rules: list[Rule] = []
        self._issues: list[RuleIssue] = []
        self._overridden: list[str] = []
        self.refresh()

    # ---- 路径 ----
    @property
    def workspace_dir(self) -> Path:
        return workspace_rules_dir(self._workspace_root)

    @property
    def user_dir(self) -> Path:
        return self._user_dir

    def dir_for(self, scope: str) -> Path:
        return self.workspace_dir if scope == SCOPE_PROJECT else self._user_dir

    # ---- 扫描结果 ----
    @property
    def rules(self) -> list[Rule]:
        """解析成功的规则（含被停用的）：项目级在前，未被覆盖的全局规则在后。"""
        return list(self._rules)

    def rules_for(self, scope: str) -> list[Rule]:
        """某一层目录解析成功的规则（含被停用、含被项目规则覆盖的全局规则）。"""
        return list(
            self._project_rules if scope == SCOPE_PROJECT else self._user_rules
        )

    @property
    def overridden(self) -> list[str]:
        """被项目级同名规则覆盖、因此未加载的全局规则名。"""
        return list(self._overridden)

    @property
    def enabled(self) -> list[Rule]:
        return [r for r in self._rules if r.name not in self._disabled]

    @property
    def issues(self) -> list[RuleIssue]:
        return list(self._issues)

    @property
    def disabled(self) -> set[str]:
        return set(self._disabled)

    def get(self, name: str) -> Rule | None:
        return next((r for r in self._rules if r.name == name), None)

    # ---- 扫描 ----
    def refresh(
        self,
        *,
        workspace_root: Path | str | None = None,
        user_dir: Path | str | None = None,
        disabled: set[str] | None = None,
    ) -> None:
        """重扫两层规则目录。扫描期间读失败只记录 issue，不抛异常到 UI。"""
        if workspace_root is not None:
            self._workspace_root = Path(workspace_root)
        if user_dir is not None:
            self._user_dir = Path(user_dir)
        if disabled is not None:
            self._disabled = set(disabled)
        self._project_rules, project_issues = discover_rules(
            self.workspace_dir, SCOPE_PROJECT
        )
        self._user_rules, user_issues = discover_rules(self._user_dir, SCOPE_USER)
        project_names = {r.name for r in self._project_rules}
        self._overridden = sorted(
            r.name for r in self._user_rules if r.name in project_names
        )
        self._rules = self._project_rules + [
            r for r in self._user_rules if r.name not in project_names
        ]
        self._issues = project_issues + user_issues

    # ---- 输出 ----
    def rules_text(self) -> str:
        """把全部启用规则拼成 system prompt 的「项目规则」与「全局规则」段落。

        没有启用规则时返回空串（system prompt 保持原样）。项目规则先于全局规则；
        超出条数或总字符上限的规则不加载，并在段落末尾写明还有多少条未加载。
        """
        enabled = self.enabled
        if not enabled:
            return ""
        groups = (
            (RULES_HEADER, [r for r in enabled if r.scope == SCOPE_PROJECT]),
            (GLOBAL_RULES_HEADER, [r for r in enabled if r.scope == SCOPE_USER]),
        )
        sections: list[str] = []
        used = 0
        loaded = 0
        skipped = 0
        for header, rules in groups:
            if not rules:
                continue
            if loaded >= MAX_RULES:
                skipped += len(rules)
                continue
            chunks: list[str] = []
            group_used = used + len(header) + (2 if sections else 0)
            for rule in rules:
                if loaded + len(chunks) >= MAX_RULES:
                    break
                section = f"## {rule.name}\n{rule.body}"
                cost = len(section) + (2 if chunks else 0)
                if group_used + cost > MAX_RULES_CHARS and (chunks or sections):
                    break
                chunks.append(section)
                group_used += cost
            if chunks:
                sections.append(header + "\n\n" + "\n\n".join(chunks))
                used = group_used
                loaded += len(chunks)
            skipped += len(rules) - len(chunks)
        if not sections:
            return ""
        text = "\n\n".join(sections)
        if skipped:
            text += f"\n\n（另有 {skipped} 条启用的规则因超出总长度上限未加载）"
        return text
