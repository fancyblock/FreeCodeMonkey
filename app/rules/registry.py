"""项目级规则注册表：扫描、停用过滤与 system prompt 段落生成。

不依赖 Qt：停用名单用字符串集合表示，JSON 编解码在这里提供，Settings 只存
一个字符串（``rules/disabled_json``）。每条启用的规则都是常驻规则，每轮任务
开始时拼进 system prompt 的「项目规则」段落；总条数与总字符都有上限，超出
的部分不加载并在段落里说明，避免把上下文预算吃光。
"""

from __future__ import annotations

import json
from pathlib import Path

from app.constants import STORE_DIR_NAME

from .loader import (
    MAX_RULES_CHARS,
    RULES_DIR_NAME,
    RULE_SUFFIX,
    Rule,
    RuleIssue,
    discover_rules,
    workspace_rules_dir,
)

MAX_RULES = 50  # 最多加载多少条启用规则；超出部分不加载并在段落里说明

RULES_HEADER = (
    "# 项目规则\n\n"
    f"以下规则来自项目目录 `{STORE_DIR_NAME}/{RULES_DIR_NAME}/`，是本项目的约定，必须遵守；"
    "与当轮用户指令冲突时，以用户指令为准。"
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
        disabled: set[str] | None = None,
    ) -> None:
        self._workspace_root = Path(workspace_root)
        self._disabled = set(disabled or ())
        self._rules: list[Rule] = []
        self._issues: list[RuleIssue] = []
        self.refresh()

    # ---- 路径 ----
    @property
    def workspace_dir(self) -> Path:
        return workspace_rules_dir(self._workspace_root)

    # ---- 扫描结果 ----
    @property
    def rules(self) -> list[Rule]:
        """全部成功解析的规则（含被停用的），按文件名排序。"""
        return list(self._rules)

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
        disabled: set[str] | None = None,
    ) -> None:
        """重扫规则目录。扫描期间读失败只记录 issue，不抛异常到 UI。"""
        if workspace_root is not None:
            self._workspace_root = Path(workspace_root)
        if disabled is not None:
            self._disabled = set(disabled)
        self._rules, self._issues = discover_rules(self.workspace_dir)

    # ---- 输出 ----
    def rules_text(self) -> str:
        """把全部启用规则拼成 system prompt 的「项目规则」段落。

        没有启用规则时返回空串（system prompt 保持原样）。超出条数或总字符
        上限的规则不加载，并在段落末尾写明还有多少条未加载。
        """
        enabled = self.enabled
        if not enabled:
            return ""
        chunks: list[str] = []
        used = len(RULES_HEADER)
        skipped = 0
        for index, rule in enumerate(enabled):
            if index >= MAX_RULES:
                skipped = len(enabled) - index
                break
            section = f"## {rule.name}\n{rule.body}"
            cost = len(section) + (2 if chunks else 0)
            if used + cost > MAX_RULES_CHARS:
                skipped = len(enabled) - index
                break
            chunks.append(section)
            used += cost
        if not chunks:
            return ""
        text = RULES_HEADER + "\n\n" + "\n\n".join(chunks)
        if skipped:
            text += f"\n\n（另有 {skipped} 条启用的规则因超出总长度上限未加载）"
        return text
