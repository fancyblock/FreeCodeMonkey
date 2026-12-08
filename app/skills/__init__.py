"""Skills：把 SKILL.md 技能包按需加载进 agent 上下文。

与界面无关、不依赖 Qt，可脱离 GUI 单独测试。三层渐进式披露：
清单（catalog）→ 正文（use_skill）→ 参考文件（read_skill_file）。
用户也可在界面上显式选定 skill，此时正文经 catalog.selected_text 直接进
system prompt；关键词自动预选由 matcher 提供，只返回名字、不直接注入。

三期增加两个正交模块：permissions（allowed-tools 预授权 / disallowed-tools
收紧，本轮有效）与 scripts（scripts/ 下脚本的受限执行）。两者都只在 skill
显式声明时才改变行为，无声明时工具表与提示词保持原样。
"""

from .catalog import (
    MAX_CATALOG_CHARS,
    MAX_CATALOG_SKILLS,
    MAX_SELECTED_CHARS,
    MAX_SELECTED_SKILLS,
    catalog_text,
    selected_text,
)
from .loader import (
    MAX_SKILL_CHARS,
    SKILL_FILE,
    Skill,
    SkillIssue,
    SkillParseError,
    SkillResourceError,
    default_user_skills_dir,
    discover_dir,
    load_skill,
    parse_frontmatter,
    workspace_skills_dir,
)
from .matcher import MAX_MATCHES, match_skills
from .permissions import (
    ALWAYS_APPROVAL_TOOLS,
    MCP_PREFIX,
    PROTECTED_TOOLS,
    READ_ONLY_TOOLS,
    SkillPolicy,
    build_policy,
    matches,
    matches_any,
    parse_tool_names,
)
from .registry import (
    SkillRegistry,
    dump_disabled,
    dump_granted,
    parse_disabled,
    parse_granted,
)
from .scripts import (
    EXECUTABLE_SUFFIXES,
    MAX_SCRIPT_BYTES,
    ScriptError,
    command_for,
    discover_scripts,
    run_skill_script,
    script_path,
    validate_args,
)

__all__ = [
    "ALWAYS_APPROVAL_TOOLS",
    "EXECUTABLE_SUFFIXES",
    "MAX_CATALOG_CHARS",
    "MAX_CATALOG_SKILLS",
    "MAX_MATCHES",
    "MAX_SCRIPT_BYTES",
    "MAX_SELECTED_CHARS",
    "MAX_SELECTED_SKILLS",
    "MAX_SKILL_CHARS",
    "MCP_PREFIX",
    "PROTECTED_TOOLS",
    "READ_ONLY_TOOLS",
    "SKILL_FILE",
    "Skill",
    "SkillIssue",
    "SkillParseError",
    "SkillPolicy",
    "SkillRegistry",
    "SkillResourceError",
    "ScriptError",
    "build_policy",
    "catalog_text",
    "command_for",
    "default_user_skills_dir",
    "discover_dir",
    "discover_scripts",
    "dump_disabled",
    "dump_granted",
    "load_skill",
    "match_skills",
    "matches",
    "matches_any",
    "parse_disabled",
    "parse_frontmatter",
    "parse_granted",
    "parse_tool_names",
    "run_skill_script",
    "script_path",
    "selected_text",
    "validate_args",
    "workspace_skills_dir",
]
