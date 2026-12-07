"""按任务文本预选 skill：保守的关键词匹配，零依赖。

命中优先级：
1. frontmatter 的 ``triggers`` 里任一触发词出现在任务文本中；
2. 没有触发词时，用 ``description`` 的片段做子串兜底。

这里只返回名字，不做注入：结果由界面勾成「预选」，用户看得见也取消得掉。
中文不做分词，一律大小写不敏感的子串比较；为避免误触发，过短的关键词
跳过，且最多返回两个。
"""

from __future__ import annotations

import re

from .loader import Skill

MAX_MATCHES = 2
MIN_KEYWORD_CHARS = 2
_SPLIT_PATTERN = re.compile(r"[,，;；、:：。()（）\[\]/|\s]+")


def split_triggers(raw: str) -> list[str]:
    """frontmatter 的 triggers 已被解析器压成字符串，这里再切成词。"""
    return [
        part.strip()
        for part in _SPLIT_PATTERN.split(raw or "")
        if len(part.strip()) >= MIN_KEYWORD_CHARS
    ]


def description_keywords(description: str) -> list[str]:
    """从描述里取可匹配的片段。

    中文描述常是一整句（如「代码审查规范」），只拿整句会让「帮我做代码审查」
    命不中；因此长片段额外取前四个字作为一个宽松关键词。
    """
    found: list[str] = []
    for part in _SPLIT_PATTERN.split(description or ""):
        part = part.strip()
        if not (MIN_KEYWORD_CHARS <= len(part) <= 20):
            continue
        found.append(part)
        if len(part) > 4:
            found.append(part[:4])
    return list(dict.fromkeys(found))


def match_skills(task: str, skills: list[Skill]) -> list[str]:
    """返回按匹配强度排序的 skill 名字，最多 ``MAX_MATCHES`` 个。"""
    text = (task or "").casefold()
    if not text.strip():
        return []
    scored: list[tuple[int, str]] = []
    for skill in skills:
        triggers = split_triggers(skill.triggers)
        hits = sum(1 for word in triggers if word.casefold() in text)
        if hits:
            # 显式触发词权重高于描述兜底
            scored.append((10 + hits, skill.name))
            continue
        keywords = description_keywords(skill.description)
        hits = sum(1 for word in keywords if word.casefold() in text)
        if hits:
            scored.append((hits, skill.name))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [name for _, name in scored[:MAX_MATCHES]]
