"""项目级规则（rules）：工作区 ``.free-code-monkey/rules/*.md`` 的常驻指令。

与 Skills 的按需加载不同，规则是常驻约定：每条启用的规则都在每轮任务开始
时拼进 system prompt 的「项目规则」段落，不占用工具表，也不进会话历史。
规则文件与 ``sessions.json`` 分开存放，由设置页的「规则」页签管理。

模块划分：
- ``loader``：规则文件路径约定、名称校验、frontmatter / 正文解析与长度上限；
- ``store``：新建、保存、删除规则文件（校验后写入规则目录）；
- ``registry``：扫描、停用过滤、按预算拼出 system prompt 段落。
"""

from .loader import (
    MAX_DESCRIPTION_CHARS,
    MAX_NAME_CHARS,
    MAX_RULE_CHARS,
    RULES_DIR_NAME,
    RULE_SUFFIX,
    Rule,
    RuleIssue,
    RuleNameError,
    RuleParseError,
    discover_rules,
    load_rule,
    parse_rule_text,
    validate_rule_name,
    workspace_rules_dir,
)
from .registry import (
    MAX_RULES,
    MAX_RULES_CHARS,
    RULES_HEADER,
    RuleRegistry,
    dump_disabled,
    parse_disabled,
)
from .store import (
    RuleStoreError,
    create_rule,
    delete_rule,
    rule_path,
    save_rule,
)

__all__ = [
    "MAX_DESCRIPTION_CHARS",
    "MAX_NAME_CHARS",
    "MAX_RULES",
    "MAX_RULES_CHARS",
    "MAX_RULE_CHARS",
    "RULES_DIR_NAME",
    "RULES_HEADER",
    "RULE_SUFFIX",
    "Rule",
    "RuleIssue",
    "RuleNameError",
    "RuleParseError",
    "RuleRegistry",
    "RuleStoreError",
    "create_rule",
    "delete_rule",
    "discover_rules",
    "dump_disabled",
    "load_rule",
    "parse_disabled",
    "parse_rule_text",
    "rule_path",
    "save_rule",
    "validate_rule_name",
    "workspace_rules_dir",
]
