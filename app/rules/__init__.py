"""规则（rules）：工作区项目级与用户级全局的常驻指令。

与 Skills 的按需加载不同，规则是常驻约定：每条启用的规则都在每轮任务开始
时拼进 system prompt。规则来源分两层：

- 项目级：工作区 ``.free-code-monkey/rules/*.md``（与 ``sessions.json`` 分开）；
- 全局：用户级应用数据目录的 ``rules/*.md``，对所有工作区生效；同名时项目级覆盖。

规则文件由设置页的「规则」页签管理。

模块划分：
- ``loader``：规则目录约定（项目级 / 全局）、名称校验、frontmatter / 正文解析与长度上限；
- ``store``：新建、保存、删除规则文件（校验后写入对应规则目录）；
- ``registry``：扫描两层目录、同名覆盖、停用过滤、按预算拼出 system prompt 段落。
"""

from .loader import (
    MAX_DESCRIPTION_CHARS,
    MAX_NAME_CHARS,
    MAX_RULE_CHARS,
    RULES_DIR_NAME,
    RULE_SUFFIX,
    SCOPE_PROJECT,
    SCOPE_USER,
    SCOPES,
    Rule,
    RuleIssue,
    RuleNameError,
    RuleParseError,
    default_user_rules_dir,
    discover_rules,
    load_rule,
    parse_rule_text,
    validate_rule_name,
    workspace_rules_dir,
)
from .registry import (
    GLOBAL_RULES_HEADER,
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
    "GLOBAL_RULES_HEADER",
    "MAX_DESCRIPTION_CHARS",
    "MAX_NAME_CHARS",
    "MAX_RULES",
    "MAX_RULES_CHARS",
    "MAX_RULE_CHARS",
    "RULES_DIR_NAME",
    "RULES_HEADER",
    "RULE_SUFFIX",
    "SCOPES",
    "SCOPE_PROJECT",
    "SCOPE_USER",
    "Rule",
    "RuleIssue",
    "RuleNameError",
    "RuleParseError",
    "RuleRegistry",
    "RuleStoreError",
    "create_rule",
    "default_user_rules_dir",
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
