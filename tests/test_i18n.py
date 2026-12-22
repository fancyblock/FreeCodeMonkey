"""字符串表守卫测试：键完整、无残留硬编码、读取与格式化行为正常。

运行：.venv\\Scripts\\python.exe tests\\test_i18n.py
"""

from __future__ import annotations

import ast
import os
import re
import sys
import unittest
from pathlib import Path
from string import Formatter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import i18n
from app.i18n import tr

APP_DIR = Path(__file__).resolve().parents[1] / "app"
# 这两处允许保留中文：i18n 自己的日志串、theme 里 QSS 的 CSS 注释
ALLOWED_FILES = {"i18n.py", "theme.py"}


def has_han(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def source_files() -> list[Path]:
    return sorted(
        path
        for path in APP_DIR.rglob("*.py")
        if "__pycache__" not in path.parts
    )


def docstring_ids(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                ids.add(id(body[0].value))
    return ids


class StringTableTest(unittest.TestCase):
    def tearDown(self) -> None:
        os.environ.pop(i18n.LOCALE_ENV, None)
        i18n.set_locale(None)
        i18n.reload_strings()

    def test_table_is_populated_with_non_empty_strings(self) -> None:
        table = i18n.strings("zh-CN")
        self.assertGreater(len(table), 100)
        for key, value in table.items():
            self.assertTrue(key.strip(), "键不能为空")
            self.assertIsInstance(value, str)
            self.assertTrue(value.strip(), f"词条为空：{key}")

    def test_all_locales_have_the_same_keys(self) -> None:
        """每份语言表的键集合必须与默认表一致，且词条都非空。"""
        base = i18n.strings("zh-CN")
        for code in i18n.SUPPORTED_LOCALE_CODES:
            table = i18n.strings(code)
            self.assertEqual(set(table), set(base), f"语言表键不一致：{code}")
            for key, value in table.items():
                self.assertTrue(str(value).strip(), f"{code} 词条为空：{key}")

    def test_placeholders_match_across_locales(self) -> None:
        """同一键的各语言模板必须保留完全相同的占位符（顺序可换，写法不能变）。"""
        pattern = re.compile(r"\{[^{}]*\}")
        base = i18n.strings("zh-CN")
        for code in i18n.SUPPORTED_LOCALE_CODES:
            if code == i18n.DEFAULT_LOCALE:
                continue
            table = i18n.strings(code)
            for key, source in base.items():
                self.assertEqual(
                    sorted(pattern.findall(table[key])),
                    sorted(pattern.findall(source)),
                    f"{code} 占位符不一致：{key}",
                )

    def test_tr_switches_language_and_normalizes_aliases(self) -> None:
        i18n.set_locale("en-US")
        self.assertEqual(tr("mcp.disabled_error"), "Disabled")
        self.assertEqual(
            tr("ui.widgets.mcp_picker.label.count", 2, 5), "MCP 2/5"
        )
        # 常见简写也能识别
        i18n.set_locale("en")
        self.assertEqual(i18n.active_locale(), "en-US")
        self.assertEqual(tr("mcp.disabled_error"), "Disabled")
        i18n.set_locale(None)
        self.assertEqual(i18n.active_locale(), "zh-CN")
        self.assertEqual(tr("mcp.disabled_error"), "已禁用")

    def test_every_referenced_key_exists(self) -> None:
        """源码里 tr("...") 的字面量键必须在表里，且键必须是字面量。"""
        table = i18n.strings("zh-CN")
        problems: list[str] = []
        for path in source_files():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "tr"
                ):
                    continue
                if not node.args or not (
                    isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)
                ):
                    problems.append(f"{path.name}:{node.lineno} 键不是字面量")
                    continue
                key = node.args[0].value
                if key not in table:
                    problems.append(f"{path.name}:{node.lineno} 缺少键 {key}")
        self.assertEqual(problems, [])

    def test_no_hardcoded_chinese_text_left(self) -> None:
        """docstring 之外不再内联中文文案（纯标点粘连串允许保留）。"""
        leftovers: list[str] = []
        for path in source_files():
            if path.name in ALLOWED_FILES:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            docs = docstring_ids(tree)
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Constant)
                    and isinstance(node.value, str)
                    and id(node) not in docs
                    and has_han(node.value)
                ):
                    preview = node.value.replace("\n", "\\n")[:40]
                    leftovers.append(f"{path.name}:{node.lineno} {preview!r}")
        self.assertEqual(leftovers, [])

    def test_templates_have_balanced_braces(self) -> None:
        formatter = Formatter()
        for code in i18n.SUPPORTED_LOCALE_CODES:
            for key, value in i18n.strings(code).items():
                try:
                    list(formatter.parse(value))
                except ValueError as exc:
                    self.fail(f"模板花括号不配对：{code}/{key}（{exc}）")

    def test_tr_formats_positional_args(self) -> None:
        self.assertEqual(
            tr("ui.widgets.mcp_picker.label.count", 2, 5), "MCP 2/5"
        )

    def test_tr_returns_raw_template_without_args(self) -> None:
        self.assertEqual(
            tr("ui.agent_bridge.approval_timeout_reason"), "等待确认超时"
        )
        # 直接返回模板时占位符保持原样，交给调用方自己 .format
        self.assertEqual(
            tr("ui.widgets.mcp_picker.label.count"), "MCP {0}/{1}"
        )

    def test_missing_key_falls_back_to_key(self) -> None:
        self.assertEqual(tr("no.such.key.exists"), "no.such.key.exists")

    def test_bad_format_args_do_not_raise(self) -> None:
        # 少传参数时返回原始模板，不让界面因为一次格式化失败崩掉
        self.assertEqual(
            tr("ui.widgets.mcp_picker.label.count", 1), "MCP {0}/{1}"
        )

    def test_unknown_locale_falls_back_to_default(self) -> None:
        os.environ[i18n.LOCALE_ENV] = "no-such-locale"
        i18n.reload_strings()
        self.assertEqual(tr("mcp.disabled_error"), "已禁用")


if __name__ == "__main__":
    unittest.main()
