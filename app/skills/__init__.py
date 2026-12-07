"""Skills：把 SKILL.md 技能包按需加载进 agent 上下文。

与界面无关、不依赖 Qt，可脱离 GUI 单独测试。三层渐进式披露：
清单（catalog）→ 正文（use_skill）→ 附属文件（read_skill_file）。
用户也可在界面上显式选定 skill，此时正文经 catalog.selected_text 直接进
system prompt；关键词自动预选由 matcher 提供，只返回名字、不直接注入。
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
from .registry import SkillRegistry, dump_disabled, parse_disabled

__all__ = [
    "MAX_CATALOG_CHARS",
    "MAX_CATALOG_SKILLS",
    "MAX_SELECTED_CHARS",
    "MAX_SELECTED_SKILLS",
    "MAX_SKILL_CHARS",
    "MAX_MATCHES",
    "SKILL_FILE",
    "Skill",
    "SkillIssue",
    "SkillParseError",
    "SkillRegistry",
    "SkillResourceError",
    "catalog_text",
    "default_user_skills_dir",
    "discover_dir",
    "dump_disabled",
    "load_skill",
    "match_skills",
    "parse_disabled",
    "parse_frontmatter",
    "selected_text",
    "workspace_skills_dir",
]
