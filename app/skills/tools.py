"""把 skill 包适配成 agent 的 ``Tool``。

前两个工具只读、免审批，因此 Plan 模式也能用，结果标了 ``pin_results``：

- ``use_skill(name)``       返回 SKILL.md 正文与参考/脚本清单（第二层披露）
- ``read_skill_file``       按受限路径读参考文件（第三层）

三期新增 ``run_skill_script``（仅当存在可执行脚本时注册）：它是本模块唯一的
执行面，``requires_approval=True`` + ``DANGER_EXEC``，因此 Plan 模式自动不可见，
且每次调用都弹确认卡、禁止「不再询问」。结果不 pin，走统一的输出截断。

``on_activate`` 把「模型按需加载了哪个 skill」实时回报给权限策略对象：工具
schema 在提交时就绑定了，运行时只能靠这个回调让 disallowed-tools / 预授权
对后续步骤生效。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from app.agent.tools import DANGER_EXEC, Tool

from .loader import Skill, SkillResourceError
from .scripts import approval_detail as _approval_detail
from .scripts import run_skill_script as _run_skill_script

MAX_ACTIVE_SKILLS = 3  # 单轮最多激活几篇正文


def _skill_text(skill: Skill) -> str:
    parts = [
        f"# Skill: {skill.name}（{skill.scope_label}）",
        f"描述：{skill.description}",
        "",
        "## 指令",
        skill.body,
        "",
        "## 参考文件",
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
    if skill.scripts:
        parts.extend(["", "## 可执行脚本", *(f"- {path}" for path in skill.scripts)])
        parts.append(
            f'\n用 run_skill_script(skill="{skill.name}", path="相对路径", args=["参数"]) 执行；'
            "args 是参数数组，不要拼命令行。每次执行都要用户确认，"
            "路径只接受上面列出的 scripts/ 下相对路径。"
        )
    return "\n".join(parts)


def build_skill_tools(
    skills: list[Skill],
    preloaded: set[str] | None = None,
    on_activate: Callable[[Skill], None] | None = None,
    workspace_root: Path | str | None = None,
) -> list[Tool]:
    """按当前可用 skill 构造工具；清单为空时返回空列表，行为与旧版一致。

    ``preloaded`` 是用户显式选定、正文已写进 system prompt 的名字：对这些
    名字 use_skill 只回一句提示，既不重复塞正文，也不占单轮加载配额。
    ``on_activate`` 在模型真的加载了一篇正文时回调，用于实时更新权限策略。
    ``workspace_root`` 是脚本执行时的 cwd；缺省用进程当前目录（测试用）。
    """
    if not skills:
        return []

    by_name = {skill.name: skill for skill in skills}
    preloaded_names = set(preloaded or ())
    # 每次提交任务都会重新构造这份工具表，因此计数器天然是「每轮」的
    loaded: dict[str, str] = {}
    cwd = Path(workspace_root) if workspace_root is not None else Path.cwd()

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
        if on_activate is not None:
            on_activate(skill)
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

    tools = [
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
                "读取已加载 skill 的参考文本文件（如 references/ 下的规范）。"
                "path 必须是 use_skill 返回的清单里列出的相对路径，不接受 .. 或绝对路径。"
                "scripts/ 下的脚本不在清单里，执行请改用 run_skill_script。"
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

    # 没有脚本的 skill 包不注册执行工具：一期/二期的工具表保持逐字不变。
    runnable = [skill for skill in skills if skill.scripts]
    if runnable:
        def run_script(args: dict[str, Any]) -> str:
            return _run_skill_script(runnable, args, cwd)

        tools.append(
            Tool(
                name="run_skill_script",
                description=(
                    "执行 skill 包 scripts/ 下的脚本。path 必须是 use_skill 返回的"
                    "脚本清单里列出的相对路径；args 是参数数组，不要拼成命令行。"
                    "解释器固定（.py/.cmd/.bat/.ps1），每次执行都要用户确认，"
                    "cwd 是工作区根目录。脚本在工作区外时同样按绝对路径定位。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "skill": {"type": "string", "description": "skill 名称"},
                        "path": {
                            "type": "string",
                            "description": "scripts/ 下的相对路径，如 scripts/build.py",
                        },
                        "args": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "参数数组；禁止 shell 元字符，最多 20 项",
                        },
                        "timeout": {
                            "type": "integer",
                            "description": "超时秒数，默认 60，上限 600",
                        },
                    },
                    "required": ["skill", "path"],
                },
                func=run_script,
                requires_approval=True,
                danger=DANGER_EXEC,
                # 按 (skill, script) 逐个确认：绝不允许「不再询问」一次放行全部脚本
                no_remember=True,
                approval_detail=_approval_detail(runnable),
            )
        )
    return tools
