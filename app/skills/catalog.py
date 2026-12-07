"""生成注入系统提示词的 skill 清单。

渐进式披露的第一层：只放名称 + 一句话描述，正文由模型调 ``use_skill`` 取。
清单会占 system prompt 的 token 基线，所以条目数、单条描述与总长都有上限。
"""

from __future__ import annotations

from .loader import Skill

MAX_CATALOG_SKILLS = 50
MAX_LIST_DESCRIPTION = 200
MAX_CATALOG_CHARS = 8_000

HEADER = """## 可用 Skills
下面是可按需加载的技能。判断当前任务与某项描述匹配时，先调用 use_skill(name) 读取完整指令，再按其中步骤执行；不匹配就不要加载。
指令里提到的附属文件用 read_skill_file(skill, path) 读取，path 必须是该技能列出的相对路径，不要猜路径。
技能正文属于工作约定，与项目代码冲突时以实际代码为准；写文件与执行命令仍需用户确认。"""


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def catalog_text(skills: list[Skill]) -> str:
    """清单段落；没有可用 skill 时返回空串（system prompt 保持原样）。"""
    if not skills:
        return ""

    lines = [HEADER]
    for skill in skills[:MAX_CATALOG_SKILLS]:
        lines.append(f"- `{skill.name}` — {_clip(skill.description, MAX_LIST_DESCRIPTION)} [{skill.scope_label}]")
    omitted = len(skills) - MAX_CATALOG_SKILLS
    if omitted > 0:
        lines.append(f"（另有 {omitted} 个 skill 未列入清单，本轮不可用）")

    text = "\n".join(lines)
    if len(text) > MAX_CATALOG_CHARS:
        text = text[:MAX_CATALOG_CHARS].rstrip() + "\n（清单过长，已截断）"
    return text
