"""项目规则文件的写入：新建、保存与删除。

路径只允许规则目录下的 ``<合法名>.md``：规则名由 :func:`validate_rule_name`
限制为字母 / 数字 / 中文 / 连字符 / 下划线，不含路径分隔符与点，因此不可能
逃出规则目录。写入前先按 loader 的同一套规则校验正文，避免把空规则或坏
frontmatter 落盘。
"""

from __future__ import annotations

from pathlib import Path

from .loader import (
    RULE_SUFFIX,
    RuleParseError,
    parse_rule_text,
    validate_rule_name,
)

from app.i18n import tr


class RuleStoreError(ValueError):
    """规则文件写入失败（名称或内容校验不通过、磁盘错误）。"""


def rule_path(directory: Path | str, name: str) -> Path:
    """规则目录下的目标路径；名字不合法抛 RuleStoreError。"""
    try:
        clean = validate_rule_name(name)
    except ValueError as exc:
        raise RuleStoreError(str(exc)) from exc
    return Path(directory) / f"{clean}{RULE_SUFFIX}"


def _validated_content(content: str) -> str:
    """确认正文可按 loader 的规则读出来，并保证以换行结尾。"""
    try:
        _meta, body = parse_rule_text(content)
    except RuleParseError as exc:
        raise RuleStoreError(str(exc)) from exc
    if not body:
        raise RuleStoreError(tr("rules.store._validated_content.1"))
    return content if content.endswith("\n") else content + "\n"


def create_rule(directory: Path | str, name: str, content: str) -> Path:
    """在规则目录新建一个规则文件；重名或内容不合法时抛 RuleStoreError。"""
    path = rule_path(directory, name)
    text = _validated_content(content)
    if path.exists():
        raise RuleStoreError(tr("rules.store.create_rule.1", path.stem))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    except OSError as exc:
        raise RuleStoreError(tr("rules.store.create_rule.2", exc)) from exc
    return path


def save_rule(directory: Path | str, name: str, content: str) -> Path:
    """覆盖已有规则文件；文件不存在或内容不合法时抛 RuleStoreError。"""
    path = rule_path(directory, name)
    text = _validated_content(content)
    if not path.is_file():
        raise RuleStoreError(tr("rules.store.save_rule.1", path.stem))
    try:
        path.write_text(text, encoding="utf-8")
    except OSError as exc:
        raise RuleStoreError(tr("rules.store.save_rule.2", exc)) from exc
    return path


def delete_rule(directory: Path | str, name: str) -> Path:
    """删除规则文件；文件不存在时抛 RuleStoreError。"""
    path = rule_path(directory, name)
    if not path.is_file():
        raise RuleStoreError(tr("rules.store.delete_rule.1", path.stem))
    try:
        path.unlink()
    except OSError as exc:
        raise RuleStoreError(tr("rules.store.delete_rule.2", exc)) from exc
    return path
