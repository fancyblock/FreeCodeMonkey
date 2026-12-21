"""字符串表：界面与提示文本统一从这里读取。

所有面向用户或模型的文案都放在 ``app/strings/<locale>.json``，代码里用
:func:`tr` 按键取文本，不再内联字面量。新增语言只需在同目录增加一份同名
JSON，并把 ``FREECODEMONKEY_LOCALE`` 指过去，调用方不用改。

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

_warned_keys: set[str] = set()


def active_locale() -> str:
    """当前语言标识；可用环境变量覆盖，默认简体中文。"""
    value = os.environ.get(LOCALE_ENV, "").strip()
    return value or DEFAULT_LOCALE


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
    text = _load(active_locale()).get(key)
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
