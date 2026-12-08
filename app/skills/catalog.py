"""生成注入系统提示词的 skill 清单与显式选择段落。

渐进式披露的第一层：只放名称 + 一句话描述，正文由模型调 ``use_skill`` 取。
用户显式勾选时另生成一段完整正文，直接拼进 system prompt（不进会话历史）。
两者都占 system prompt 的 token 基线，所以条目数、单条描述与总长都有上限。
"""

from __future__ import annotations

from .loader import Skill

MAX_CATALOG_SKILLS = 50
MAX_LIST_DESCRIPTION = 200
MAX_CATALOG_CHARS = 8_000
# 用户显式选中的正文直接进 system prompt，而 system 段不参与上下文压缩：
# 篇数与总字符都必须封顶，否则会持续挤占工具输出的可用预算。
MAX_SELECTED_SKILLS = 3
MAX_SELECTED_CHARS = 30_000

HEADER = """## 可用 Skills
下面是可按需加载的技能。判断当前任务与某项描述匹配时，先调用 use_skill(name) 读取完整指令，再按其中步骤执行；不匹配就不要加载。
指令里提到的参考文件用 read_skill_file(skill, path) 读取，path 必须是该技能列出的相对路径，不要猜路径。
scripts/ 下的脚本用 run_skill_script(skill, path, args) 执行，每次都要用户确认；不要读脚本源码当作规范。
技能正文属于工作约定，与项目代码冲突时以实际代码为准；写文件与执行命令默认仍需用户确认，
仅当用户在设置里授权了该 skill 的 allowed-tools 时，声明的工具本轮才可能免确认。
skill 也可能用 disallowed-tools 禁用某些工具；被禁时换用其它工具，不要原样重试。"""

SELECTED_HEADER = """## 本轮用户指定的 Skills
以下技能由用户在界面上显式选定，正文已完整给出，不要再对这些技能调用 use_skill。
它们是工作约定：与用户当前任务冲突时以任务为准；工具能力边界以设置里的授权与
disallowed-tools 声明为准，不因加载 skill 自动放宽审批或绕过 Plan 模式的只读限制。
需要参考文件时用 read_skill_file(skill, path) 读取，path 必须取自下方列出的相对路径；
脚本用 run_skill_script 执行且每次都要确认。"""


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def catalog_text(skills: list[Skill], exclude: set[str] | None = None) -> str:
    """清单段落；没有可按需加载的 skill 时返回空串（system prompt 保持原样）。

    ``exclude`` 里的名字是已显式加载正文的 skill，再从清单里列一遍只会
    诱使模型重复调用 use_skill。
    """
    skipped = set(exclude or ())
    available = [skill for skill in skills if skill.name not in skipped]
    if not available:
        return ""

    lines = [HEADER]
    for skill in available[:MAX_CATALOG_SKILLS]:
        lines.append(f"- `{skill.name}` — {_clip(skill.description, MAX_LIST_DESCRIPTION)} [{skill.scope_label}]")
    omitted = len(available) - MAX_CATALOG_SKILLS
    if omitted > 0:
        lines.append(f"（另有 {omitted} 个 skill 未列入清单，本轮不可用）")

    text = "\n".join(lines)
    if len(text) > MAX_CATALOG_CHARS:
        text = text[:MAX_CATALOG_CHARS].rstrip() + "\n（清单过长，已截断）"
    return text


def selected_text(skills: list[Skill]) -> tuple[str, list[Skill]]:
    """把用户显式选中的 skill 正文拼成 system prompt 的追加段落。

    返回 ``(段落, 实际加载的 skill 列表)``：超过篇数或字符上限的部分会被丢弃，
    调用方按返回的列表给用户提示，避免「勾了却没生效」还不说明。
    """
    chosen: list[Skill] = []
    total = 0
    for skill in skills[:MAX_SELECTED_SKILLS]:
        cost = len(skill.body) + 400  # 标题、描述、附属文件清单的粗略开销
        if chosen and total + cost > MAX_SELECTED_CHARS:
            break
        chosen.append(skill)
        total += cost
    if not chosen:
        return "", []

    lines = [SELECTED_HEADER]
    for skill in chosen:
        lines.extend(
            [
                "",
                f"### Skill: {skill.name}（{skill.scope_label}）",
                f"描述：{skill.description}",
                "",
                "#### 指令",
                skill.body,
            ]
        )
        resources = skill.resources
        if resources:
            lines.extend(
                ["", "#### 参考文件（read_skill_file）", *(f"- {path}" for path in resources)]
            )
        if skill.scripts:
            lines.extend(
                [
                    "",
                    "#### 可执行脚本（run_skill_script，每次都要确认）",
                    *(f"- {path}" for path in skill.scripts),
                ]
            )
    return "\n".join(lines), chosen
