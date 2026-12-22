"""生成注入系统提示词的 skill 清单与显式选择段落。

渐进式披露的第一层：只放名称 + 一句话描述，正文由模型调 ``use_skill`` 取。
用户显式勾选时另生成一段完整正文，直接拼进 system prompt（不进会话历史）。
两者都占 system prompt 的 token 基线，所以条目数、单条描述与总长都有上限。
"""

from __future__ import annotations

from .loader import Skill

from app.i18n import tr

MAX_CATALOG_SKILLS = 50
MAX_LIST_DESCRIPTION = 200
MAX_CATALOG_CHARS = 8_000
# 用户显式选中的正文直接进 system prompt，而 system 段不参与上下文压缩：
# 篇数与总字符都必须封顶，否则会持续挤占工具输出的可用预算。
MAX_SELECTED_SKILLS = 3
MAX_SELECTED_CHARS = 30_000

HEADER = tr("skills.catalog.1")

SELECTED_HEADER = tr("skills.catalog.2")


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
        lines.append(tr("skills.catalog.catalog_text.1", omitted))

    text = "\n".join(lines)
    if len(text) > MAX_CATALOG_CHARS:
        text = text[:MAX_CATALOG_CHARS].rstrip() + tr("skills.catalog.catalog_text.2")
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
                f"### Skill: {skill.name}{tr('punctuation.lparen')}{skill.scope_label}{tr('punctuation.rparen')}",
                tr("skills.catalog.selected_text.1", skill.description),
                "",
                tr("skills.catalog.selected_text.2"),
                skill.body,
            ]
        )
        resources = skill.resources
        if resources:
            lines.extend(
                ["", tr("skills.catalog.selected_text.3"), *(f"- {path}" for path in resources)]
            )
        if skill.scripts:
            lines.extend(
                [
                    "",
                    tr("skills.catalog.selected_text.4"),
                    *(f"- {path}" for path in skill.scripts),
                ]
            )
    return "\n".join(lines), chosen
