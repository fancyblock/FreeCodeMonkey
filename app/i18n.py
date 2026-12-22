"""字符串表：界面与提示文本统一从这里读取。

所有面向用户或模型的文案都放在 ``app/strings/<locale>.json``，代码里用
:func:`tr` 按键取文本，不再内联字面量。新增语言只需在同目录增加一份同名
JSON，在 :data:`SUPPORTED_LOCALES` 里登记，界面菜单就会多出对应选项。

约定：
- 键按模块与作用域分层，例如
  ``ui.dialogs.settings_dialog.SettingsDialog._build_ui.1``；
- 模板占位符用 ``{0}`` / ``{name}``。调用 :func:`tr` 时传了参数就按
  ``str.format`` 填充；不传参数则原样返回模板，便于调用方自己接 ``.format``；
- 查不到键时只记录一次警告并返回键名本身，不让界面因为一个漏词条崩掉。
"""

from __future__ import annotations

import json
import logging
import os
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_LOCALE = "zh-CN"
LOCALE_ENV = "FREECODEMONKEY_LOCALE"
STRINGS_DIR = Path(__file__).resolve().parent / "strings"

# 支持的语言：语言标识与通常写法（别名）都归一到规范标识
SUPPORTED_LOCALES: tuple[tuple[str, str], ...] = (
    ("zh-CN", "简体中文"),
    ("en-US", "English"),
)
SUPPORTED_LOCALE_CODES = tuple(code for code, _ in SUPPORTED_LOCALES)
_LOCALE_ALIASES = {
    "zh": "zh-CN",
    "zh-cn": "zh-CN",
    "zh-hans": "zh-CN",
    "zh-hans-cn": "zh-CN",
    "en": "en-US",
    "en-us": "en-US",
    "en-gb": "en-US",
}

# 运行时通过 set_locale() 指定的语言；环境变量优先级更高，方便测试与临时覆盖
_override_locale: str | None = None
_warned_keys: set[str] = set()


def normalize_locale(value: str) -> str:
    """把 zh / en / en_US 等写法归一到规范语言标识；不认识的保持原样。"""
    raw = value.strip()
    if not raw:
        return ""
    lowered = raw.replace("_", "-").lower()
    if lowered in _LOCALE_ALIASES:
        return _LOCALE_ALIASES[lowered]
    for code in SUPPORTED_LOCALE_CODES:
        if lowered == code.lower():
            return code
    return raw


def active_locale() -> str:
    """当前语言标识；环境变量优先，其次 set_locale()，默认简体中文。"""
    value = os.environ.get(LOCALE_ENV, "").strip()
    if value:
        return normalize_locale(value)
    return _override_locale or DEFAULT_LOCALE


def set_locale(locale_name: str | None) -> None:
    """设置运行时语言（传 None 恢复默认）。不会自动刷新已构建的界面。"""
    global _override_locale
    normalized = normalize_locale(locale_name or "")
    _override_locale = normalized or None
    _warned_keys.clear()


@lru_cache(maxsize=None)
def _load(locale_name: str) -> dict[str, str]:
    path = STRINGS_DIR / f"{locale_name}.json"
    try:
        with path.open(encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        logger.warning("字符串表不存在：%s", path)
        if locale_name != DEFAULT_LOCALE:
            return _load(DEFAULT_LOCALE)
        return {}
    except (OSError, ValueError) as exc:
        logger.warning("字符串表读取失败：%s（%s）", path, exc)
        return {}
    if not isinstance(data, dict):
        logger.warning("字符串表格式错误（应为 JSON 对象）：%s", path)
        return {}
    return {str(key): str(value) for key, value in data.items()}


def strings(locale_name: str | None = None) -> dict[str, str]:
    """返回某份字符串表的副本（只读用途，测试与工具用）。"""
    return dict(_load(locale_name or active_locale()))


def tr(key: str, *args: object, **kwargs: object) -> str:
    """按 key 取文案；传了参数时按模板格式化。"""
    locale_name = active_locale()
    text = _load(locale_name).get(key)
    if text is None and locale_name != DEFAULT_LOCALE:
        # 某份语言表缺词条时回落默认语言，至少别把键名直接甩给用户
        text = _load(DEFAULT_LOCALE).get(key)
    if text is None:
        if key not in _warned_keys:
            _warned_keys.add(key)
            logger.warning("字符串表缺少键：%s", key)
        return key
    if args or kwargs:
        try:
            return text.format(*args, **kwargs)
        except (IndexError, KeyError, ValueError) as exc:
            logger.warning("字符串模板格式化失败：%s（%s）", key, exc)
            return text
    return text


def reload_strings() -> None:
    """清空字符串表缓存（改表文件或切换语言后调用）。"""
    _load.cache_clear()
    _warned_keys.clear()
