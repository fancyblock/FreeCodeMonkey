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
from app.i18n import tr

from .loader import Skill, SkillResourceError
from .scripts import approval_detail as _approval_detail
from .scripts import run_skill_script as _run_skill_script

MAX_ACTIVE_SKILLS = 3  # 单轮最多激活几篇正文


def _skill_text(skill: Skill) -> str:
    parts = [
        f"# Skill: {skill.name}{tr('punctuation.lparen')}{skill.scope_label}{tr('punctuation.rparen')}",
        tr("skills.tools._skill_text.1", skill.description),
        "",
        tr("skills.tools._skill_text.2"),
        skill.body,
        "",
        tr("skills.tools._skill_text.3"),
    ]
    resources = skill.resources
    if resources:
        parts.extend(f"- {path}" for path in resources)
        parts.append(
            tr("skills.tools._skill_text.4", skill.name)
        )
    else:
        parts.append(tr("skills.tools._skill_text.5"))
    if skill.scripts:
        parts.extend(["", tr("skills.tools._skill_text.6"), *(f"- {path}" for path in skill.scripts)])
        parts.append(
            tr("skills.tools._skill_text.7", skill.name)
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
            return tr("skills.tools.build_skill_tools.use_skill.1")
        if name in preloaded_names:
            return (
                tr("skills.tools.build_skill_tools.use_skill.2", name)
            )
        skill = by_name.get(name)
        if skill is None:
            available = tr("punctuation.list_sep").join(by_name)
            return tr("skills.tools.build_skill_tools.use_skill.3", name, available)
        if name not in loaded and len(loaded) >= MAX_ACTIVE_SKILLS:
            return (
                tr("skills.tools.build_skill_tools.use_skill.4", MAX_ACTIVE_SKILLS, tr("punctuation.list_sep").join(loaded))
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
            return tr("skills.tools.build_skill_tools.read_skill_file.1")
        skill = by_name.get(name)
        if skill is None:
            return tr("skills.tools.build_skill_tools.read_skill_file.2", name)
        try:
            return skill.read_resource(path)
        except SkillResourceError as exc:
            return tr("skills.tools.build_skill_tools.read_skill_file.3", exc)

    tools = [
        Tool(
            name="use_skill",
            description=(
                tr("skills.tools.build_skill_tools.1")
            ),
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": tr("skills.tools.build_skill_tools.2")},
                },
                "required": ["name"],
            },
            func=use_skill,
            pin_results=True,
        ),
        Tool(
            name="read_skill_file",
            description=(
                tr("skills.tools.build_skill_tools.3")
            ),
            parameters={
                "type": "object",
                "properties": {
                    "skill": {"type": "string", "description": tr("skills.tools.build_skill_tools.4")},
                    "path": {"type": "string", "description": tr("skills.tools.build_skill_tools.5")},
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
                    tr("skills.tools.build_skill_tools.6")
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "skill": {"type": "string", "description": tr("skills.tools.build_skill_tools.7")},
                        "path": {
                            "type": "string",
                            "description": tr("skills.tools.build_skill_tools.8"),
                        },
                        "args": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": tr("skills.tools.build_skill_tools.9"),
                        },
                        "timeout": {
                            "type": "integer",
                            "description": tr("skills.tools.build_skill_tools.10"),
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
