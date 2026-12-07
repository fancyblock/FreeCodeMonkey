"""把 skill 包适配成 agent 的 ``Tool``。

两个工具都是只读、免审批，因此 Plan 模式也能用：

- ``use_skill(name)``     返回 SKILL.md 正文与附属文件清单（渐进式披露第二层）
- ``read_skill_file``     按受限路径读附属文件（第三层）

两者的结果都标了 ``pin_results``：runtime 的上下文压缩会跳过它们，
否则长任务里技能指令会被压成占位符，模型执行到一半就「忘了」规范。
代价是这些内容不可压缩，所以正文长度、单轮激活数都有硬上限。
"""

from __future__ import annotations

from typing import Any

from app.agent.tools import Tool

from .loader import Skill, SkillResourceError

MAX_ACTIVE_SKILLS = 3  # 单轮最多激活几篇正文


def _skill_text(skill: Skill) -> str:
    parts = [
        f"# Skill: {skill.name}（{skill.scope_label}）",
        f"描述：{skill.description}",
        "",
        "## 指令",
        skill.body,
        "",
        "## 附属文件",
    ]
    resources = skill.resources
    if resources:
        parts.extend(f"- {path}" for path in resources)
        parts.append(
            f'\n用 read_skill_file(skill="{skill.name}", path="相对路径") 读取。'
            "不要猜没列出的路径，也不要读取 skill 目录之外的文件。"
        )
    else:
        parts.append("（无）")
    return "\n".join(parts)


def build_skill_tools(
    skills: list[Skill], preloaded: set[str] | None = None
) -> list[Tool]:
    """按当前可用 skill 构造工具；清单为空时返回空列表，行为与旧版一致。

    ``preloaded`` 是用户显式选定、正文已写进 system prompt 的名字：对这些
    名字 use_skill 只回一句提示，既不重复塞正文，也不占单轮加载配额。
    """
    if not skills:
        return []

    by_name = {skill.name: skill for skill in skills}
    preloaded_names = set(preloaded or ())
    # 每次提交任务都会重新构造这份工具表，因此计数器天然是「每轮」的
    loaded: dict[str, str] = {}

    def use_skill(args: dict[str, Any]) -> str:
        name = str(args.get("name") or "").strip()
        if not name:
            return "错误：缺少 name 参数"
        if name in preloaded_names:
            return (
                f"skill {name!r} 的正文已在本轮系统提示词里给出，无需重复加载。"
                "附属文件仍可用 read_skill_file 读取。"
            )
        skill = by_name.get(name)
        if skill is None:
            available = "、".join(by_name)
            return f"错误：skill {name!r} 不存在或已停用。可用 skill：{available}"
        if name not in loaded and len(loaded) >= MAX_ACTIVE_SKILLS:
            return (
                f"错误：本轮最多加载 {MAX_ACTIVE_SKILLS} 个 skill"
                f"（已加载 {'、'.join(loaded)}）。请复用已加载的指令，不要重复加载。"
            )
        text = _skill_text(skill)
        loaded[name] = text
        return text

    def read_skill_file(args: dict[str, Any]) -> str:
        name = str(args.get("skill") or "").strip()
        path = str(args.get("path") or "").strip()
        if not name or not path:
            return "错误：缺少 skill 或 path 参数"
        skill = by_name.get(name)
        if skill is None:
            return f"错误：skill {name!r} 不存在或已停用"
        try:
            return skill.read_resource(path)
        except SkillResourceError as exc:
            return f"错误：{exc}"

    return [
        Tool(
            name="use_skill",
            description=(
                "按需加载一个 skill 的完整指令。系统提示词里列了可用 skill 的名称与描述；"
                "判断任务匹配时先调用本工具，再严格按返回的指令执行。"
                "不匹配时不要加载。单轮最多加载 3 个。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "清单里的 skill 名称"},
                },
                "required": ["name"],
            },
            func=use_skill,
            pin_results=True,
        ),
        Tool(
            name="read_skill_file",
            description=(
                "读取已加载 skill 的附属文本文件（如 references/ 下的规范）。"
                "path 必须是 use_skill 返回的清单里列出的相对路径，不接受 .. 或绝对路径。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "skill": {"type": "string", "description": "skill 名称"},
                    "path": {"type": "string", "description": "相对 skill 根目录的路径"},
                },
                "required": ["skill", "path"],
            },
            func=read_skill_file,
            pin_results=True,
        ),
    ]
