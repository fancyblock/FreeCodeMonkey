"""Skill 的工具权限：字段解析、多 skill 合并与逐次调用裁决。

三期采用「生态语义 + 用户授权」，与一期「skill 不改变工具能力边界」的区别
必须显式写清楚：

- ``allowed-tools`` 是**本轮预授权免审批**，不是工具白名单。它只有在设置页
  对该 skill 显式授权（granted）后才生效；每次提交任务重新计算，不跨轮保留，
  也不写进会话历史。
- ``disallowed-tools`` 才是真正的收紧：命中的工具本轮不可用。
- 多个激活 skill：deny 取**并集**、allow 取**交集**（都取更保守的一侧）；
  deny 优先于 allow。参与 allow 交集的是「已授权且声明了 allowed-tools」的
  skill，没声明或没授权的不参与，否则会把整轮锁死。
- MCP 工具与 ``run_skill_script`` 一律不豁免审批；Plan 模式的只读边界由
  ``Workspace(read_only=True)`` 与 runtime 的 Plan 分支保证，不受本模块影响。
- 无权限字段时不施加任何约束：工具表与 system prompt 逐字不变。

本模块不依赖 Qt、不依赖 agent runtime，可单独测试。
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Iterable

if TYPE_CHECKING:  # 避免 loader.py ↔ permissions.py 的运行时循环
    from .loader import Skill

MCP_PREFIX = "mcp__"
# 这两个工具是渐进式披露的入口，禁掉它们等于让模型再也无法加载后续规范
PROTECTED_TOOLS = frozenset({"use_skill", "read_skill_file"})
# 脚本执行决策上要求「每次审批」，不允许被 allowed-tools 预授权
ALWAYS_APPROVAL_TOOLS = frozenset({"run_skill_script"})
# 预授权对只读工具没有意义（它们本来就不审批），留着只会让交集虚胖
READ_ONLY_TOOLS = frozenset(
    {
        "read_file", "list_dir", "grep", "outline", "read_symbol", "syntax_check",
        "use_skill", "read_skill_file",
    }
)

_PATTERN_CHARS = re.compile(r"^[A-Za-z0-9_.*-]+$")
_SPLIT = re.compile(r"[,\s]+")
# 官方 skill 常见的带参数规则 Bash(git add *)：本项目只按工具名近似，
# 整段丢弃比按空格拆开后留下 "add" 这种假工具名更安全。
_PARAM_RULE = re.compile(r"[A-Za-z0-9_-]+\([^)]*\)")


def parse_tool_names(raw: str) -> tuple[str, ...]:
    """把 frontmatter 值拆成合法的工具名模式。

    兼容三种写法：单行 ``[a, b]``、多行 ``- a``（解析器已拼成 ``"a, b"``）、
    以及单个标量。
    """
    if not raw or not raw.strip():
        return ()
    found: list[str] = []
    for token in _SPLIT.split(_PARAM_RULE.sub(" ", raw).strip()):
        item = token.strip().strip("'\"")
        if not item or not _PATTERN_CHARS.match(item):
            continue
        if item in ("*", f"{MCP_PREFIX}*"):
            # 通配所有 MCP server 风险太大，明确拒绝
            continue
        if "*" in item and not (
            item.startswith(MCP_PREFIX)
            and item.endswith("*")
            and item.count("__") >= 2  # 只允许 mcp__<server>__*
        ):
            continue
        if item not in found:
            found.append(item)
    return tuple(found)


def matches(name: str, pattern: str) -> bool:
    """工具名是否命中一个模式；只支持精确名与 ``mcp__<server>__*``。"""
    if name == pattern:
        return True
    if pattern.startswith(MCP_PREFIX) and pattern.endswith("*"):
        return name.startswith(pattern[:-1])
    return False


def matches_any(name: str, patterns: Iterable[str]) -> bool:
    return any(matches(name, pattern) for pattern in patterns)


class SkillPolicy:
    """一轮任务内生效的 skill 权限状态（可变对象，由 UI 与工具闭包共享）。

    ``use_skill`` 按需加载 skill 时会调用 :meth:`activate` 原地更新，因此
    runtime 每次裁决调用都能读到最新状态——工具 schema 提交时已绑定，这是
    覆盖「模型自行加载」这一路径的必要手段。
    """

    def __init__(
        self,
        granted_ids: set[str] | None = None,
        available: Iterable[str] = (),
    ) -> None:
        self._granted = set(granted_ids or ())
        self._available: tuple[str, ...] = tuple(available)
        self._active: dict[str, Any] = {}
        self._denied: set[str] = set()
        self._preapproved: set[str] = set()
        self._notes: list[str] = []
        self._recompute()

    # ---- 输入 ----
    def set_available(self, names: Iterable[str]) -> None:
        """填入本轮完整工具名（含 MCP 与 skill 工具），用于展开通配模式。"""
        self._available = tuple(names)
        self._recompute()

    def activate(self, skill: Skill) -> None:
        """激活一个 skill（显式选择或模型 use_skill 都走这里）。"""
        if skill.skill_id in self._active:
            return
        self._active[skill.skill_id] = skill
        self._recompute()

    def activate_many(self, skills: Iterable[Skill]) -> None:
        changed = False
        for skill in skills:
            if skill.skill_id not in self._active:
                self._active[skill.skill_id] = skill
                changed = True
        if changed:
            self._recompute()

    # ---- 输出 ----
    @property
    def active_names(self) -> list[str]:
        return sorted(skill.name for skill in self._active.values())

    @property
    def denied(self) -> set[str]:
        return set(self._denied)

    @property
    def preapproved(self) -> set[str]:
        return set(self._preapproved)

    @property
    def note(self) -> str:
        return "\n".join(self._notes)

    def allowed_tool_names(self) -> set[str] | None:
        """提交时预裁剪用；没有 deny 时返回 None（不裁剪，零回归）。

        available 为空说明调用方还没填入本轮工具名（或探测失败），此时不能
        返回空集合——那会把全部工具裁掉，等于把整轮任务锁死。宁可不裁剪。
        """
        if not self._denied or not self._available:
            return None
        return set(self._available) - self._denied

    def is_denied(self, name: str) -> bool:
        return name in self._denied

    def is_preapproved(self, name: str, tool: Any) -> bool:
        """该调用能否跳过审批卡。tool 是 agent 的 Tool 实例（鸭子类型）。"""
        if not getattr(tool, "requires_approval", False):
            return False
        if self.is_denied(name):
            return False
        if name.startswith(MCP_PREFIX) or name in ALWAYS_APPROVAL_TOOLS:
            return False
        return name in self._preapproved

    def denied_reason(self, name: str) -> str:
        return (
            f"错误：本轮激活的 skill 禁止使用工具 {name}。"
            "请换用其它工具完成，或先在「编辑 → 设置 → Skills」调整该 skill 的 "
            "disallowed-tools 声明。不要原样重试。"
        )

    # ---- 内部 ----
    def _recompute(self) -> None:
        skills = list(self._active.values())
        declared = [
            skill for skill in skills
            if skill.allowed_tools or skill.disallowed_tools
        ]

        deny_patterns: set[str] = set()
        for skill in declared:
            deny_patterns.update(skill.disallowed_tools)
        self._denied = {
            name for name in self._available
            if name not in PROTECTED_TOOLS and matches_any(name, deny_patterns)
        }

        grantable = [
            skill for skill in declared
            if skill.allowed_tools and skill.skill_id in self._granted
        ]
        if grantable:
            groups = [
                {
                    name for name in self._available
                    if matches_any(name, skill.allowed_tools)
                }
                for skill in grantable
            ]
            approved = set.intersection(*groups) if groups else set()
        else:
            approved = set()
        self._preapproved = {
            name for name in approved
            if name not in self._denied
            and name not in READ_ONLY_TOOLS
            and name not in ALWAYS_APPROVAL_TOOLS
            and not name.startswith(MCP_PREFIX)
        }

        notes: list[str] = []
        ungranted = [
            skill.name for skill in declared
            if skill.allowed_tools and skill.skill_id not in self._granted
        ]
        if ungranted:
            notes.append(
                "skill " + "、".join(ungranted)
                + " 声明了 allowed-tools，但未在设置里授权，本轮不生效；"
                "如需免审批请在「编辑 → 设置 → Skills」勾选信任。"
            )
        if grantable and not self._preapproved and any(s.allowed_tools for s in grantable):
            notes.append(
                "本轮多个 skill 的 allowed-tools 范围不相交，预授权为空："
                "写文件与执行命令仍需逐次确认，只读工具不受影响。"
            )
        if self._denied:
            notes.append("本轮已被 skill 禁用的工具：" + "、".join(sorted(self._denied)))
        self._notes = notes


def build_policy(
    skills: Iterable[Skill],
    granted_ids: set[str] | None = None,
    available: Iterable[str] = (),
) -> SkillPolicy:
    """构造并一次性激活一批（提交时已显式选中的）skill。"""
    policy = SkillPolicy(granted_ids=granted_ids, available=available)
    policy.activate_many(skills)
    return policy
