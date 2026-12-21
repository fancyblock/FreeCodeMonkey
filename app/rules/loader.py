"""项目级规则（rules）的发现与解析。

一条规则是工作区 ``.free-code-monkey/rules/`` 下的一个独立 Markdown 文件，
与 ``sessions.json`` 分开存放、互不影响：文件名（去掉 ``.md``）就是规则名，
正文可选带一段 YAML frontmatter（只认 ``description`` 这类标量）用于界面提示。
启用状态不写进文件，由 ``RuleRegistry`` 按用户配置的停用名单过滤。

与 Skills 一样刻意不引入 PyYAML：frontmatter 只需要标量键值，手写解析器足够，
不会执行任何代码；结构不合法或正文为空时该条规则记为 issue，不影响其它规则。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from app.constants import STORE_DIR_NAME

RULES_DIR_NAME = "rules"
RULE_SUFFIX = ".md"
MAX_RULE_CHARS = 8_000        # 单条正文上限，超出截断并明确告知模型
MAX_RULES_CHARS = 24_000      # 全部启用规则拼进 system prompt 的总上限
MAX_DESCRIPTION_CHARS = 512   # frontmatter description 上限（只用于界面提示）
MAX_NAME_CHARS = 64

_NAME_PATTERN = re.compile(r"^[\w][\w-]{0,63}$")
_KEY_PATTERN = re.compile(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$")


class RuleParseError(ValueError):
    """规则文件结构不合法。"""


class RuleNameError(ValueError):
    """规则名不合法（空、含路径分隔符 / 空格、或过长）。"""


@dataclass(frozen=True)
class RuleIssue:
    """一份没能加载的规则；设置页用它显示原因，不影响其它规则。"""

    path: Path
    reason: str


@dataclass(frozen=True)
class Rule:
    """一份已解析的规则。正文在发现阶段读入内存（有长度上限）。"""

    name: str
    description: str
    body: str
    path: Path
    truncated: bool = False


def workspace_rules_dir(root: Path | str) -> Path:
    """工作区级规则目录：``<root>/.free-code-monkey/rules``（与会话文件分开）。"""
    return Path(root) / STORE_DIR_NAME / RULES_DIR_NAME


def validate_rule_name(name: str) -> str:
    """把用户输入收敛成合法规则名（去掉可选的 .md 后缀）；不合法抛 RuleNameError。"""
    text = (name or "").strip()
    if text.lower().endswith(RULE_SUFFIX):
        text = text[: -len(RULE_SUFFIX)]
    if not text:
        raise RuleNameError("规则名不能为空")
    if not _NAME_PATTERN.match(text):
        raise RuleNameError(
            f"规则名不合法：{name!r}（只允许字母、数字、中文、连字符与下划线，1–{MAX_NAME_CHARS} 个字符，不含空格与路径分隔符）"
        )
    return text


def parse_rule_text(text: str) -> tuple[dict[str, str], str]:
    """拆出可选的 frontmatter 与正文。

    没有 frontmatter 时整份文本都是正文；只有首行是 ``---`` 时才按
    frontmatter 解析，缺少结束标记视为结构错误。只识别标量键值，复杂 YAML
    行按「跳过该行」处理。
    """
    lines = text.lstrip("\ufeff").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, "\n".join(lines).strip()

    end = -1
    for index in range(1, len(lines)):
        if lines[index].strip() in ("---", "..."):
            end = index
            break
    if end < 0:
        raise RuleParseError("frontmatter 缺少结束标记 ---")

    meta: dict[str, str] = {}
    for line in lines[1:end]:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        matched = _KEY_PATTERN.match(stripped)
        if not matched:
            continue  # 复杂 YAML 行：跳过而不是把整条规则判死
        value = matched.group(2).strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        meta[matched.group(1)] = value
    return meta, "\n".join(lines[end + 1:]).strip()


def load_rule(path: Path) -> Rule:
    """解析一个规则文件；任何结构问题都抛 RuleParseError。"""
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise RuleParseError("规则文件不是 UTF-8 文本") from exc
    except OSError as exc:
        raise RuleParseError(f"读取失败：{exc}") from exc

    meta, body = parse_rule_text(raw)
    description = meta.get("description", "").strip()[:MAX_DESCRIPTION_CHARS]
    if not body:
        raise RuleParseError("规则正文为空")
    truncated = len(body) > MAX_RULE_CHARS
    if truncated:
        body = (
            body[:MAX_RULE_CHARS].rstrip()
            + f"\n\n（正文超过 {MAX_RULE_CHARS} 字符，已截断）"
        )
    return Rule(
        name=path.stem,
        description=description,
        body=body,
        path=path.resolve(),
        truncated=truncated,
    )


def discover_rules(base: Path) -> tuple[list[Rule], list[RuleIssue]]:
    """扫描规则目录下的 ``*.md`` 文件。目录不存在是正常情况，不创建、不报错。"""
    rules: list[Rule] = []
    issues: list[RuleIssue] = []
    if not base.is_dir():
        return rules, issues
    for path in sorted(base.iterdir(), key=lambda p: p.name):
        if path.name.startswith(".") or not path.is_file():
            continue
        if path.suffix.lower() != RULE_SUFFIX:
            continue
        try:
            rules.append(load_rule(path))
        except RuleParseError as exc:
            issues.append(RuleIssue(path=path, reason=str(exc)))
        except OSError as exc:  # 权限 / 坏链接：单个文件失败不影响整批
            issues.append(RuleIssue(path=path, reason=f"读取失败：{exc}"))
    return rules, issues
