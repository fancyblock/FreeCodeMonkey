"""规则（rules）：项目级 + 全局的发现解析、读写、注入、设置页与主窗口接线。

offscreen 运行，不需要显示器或模型（运行时用假模型）：
.venv\\Scripts\\python.exe tests\\test_rules.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field
from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtWidgets import QApplication, QMessageBox

from app.agent import AgentRuntime, ApprovalDecision, Workspace
from app.agent.prompts import BUILD_PROMPT
from app.config import Settings
from app.core import ProviderConfig, ProviderManager, ProviderStore
from app.mcp import McpClientManager
from app.rules import (
    GLOBAL_RULES_HEADER,
    MAX_RULE_CHARS,
    MAX_RULES,
    RULES_DIR_NAME,
    SCOPE_PROJECT,
    SCOPE_USER,
    RuleNameError,
    RuleParseError,
    RuleRegistry,
    RuleStoreError,
    create_rule,
    default_user_rules_dir,
    delete_rule,
    discover_rules,
    dump_disabled,
    load_rule,
    parse_disabled,
    parse_rule_text,
    save_rule,
    validate_rule_name,
    workspace_rules_dir,
)
from app.skills import SkillRegistry
from app.ui import MainWindow
from app.ui.dialogs.settings_dialog import SettingsDialog
from app.ui.rules_watcher import RulesWatcher
from app.ui.sessions import workspace_store_path
from store_support import workspace_store_factory


def write_rule_file(directory: Path, name: str, text: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.md"
    path.write_text(text, encoding="utf-8")
    return path


def write_rule(root: Path, name: str, text: str) -> Path:
    return write_rule_file(workspace_rules_dir(root), name, text)


def write_user_rule(user_dir: Path, name: str, text: str) -> Path:
    return write_rule_file(user_dir, name, text)


class ScriptedChatModel(BaseChatModel):
    """按顺序返回预设回复的假模型。"""

    responses: list = Field(default_factory=list)
    calls: int = 0
    received_messages: list = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted"

    @property
    def _identifying_params(self) -> dict:
        return {}

    def bind_tools(self, tools, **kwargs):  # noqa: ANN001
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):  # noqa: ANN001
        self.received_messages.append(list(messages))
        index = min(self.calls, len(self.responses) - 1)
        self.calls += 1
        return ChatResult(generations=[ChatGeneration(message=self.responses[index])])


class AllowAll:
    def request(self, req):  # noqa: ANN001
        return ApprovalDecision(allowed=True, reason="test")


class RuleLoaderTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "workspace"
        self.root.mkdir()
        self.rules_dir = workspace_rules_dir(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_discovers_markdown_rules_and_ignores_other_files(self) -> None:
        write_rule(
            self.root,
            "style",
            "---\ndescription: 代码风格\n---\n\n# 代码风格\n\n用 4 空格缩进\n",
        )
        write_rule(self.root, "tests", "# 测试\n\n改完跑 unittest\n")
        (self.rules_dir / ".hidden.md").write_text("# 隐藏\n", encoding="utf-8")
        (self.rules_dir / "note.txt").write_text("不是规则\n", encoding="utf-8")
        (self.rules_dir / "sub").mkdir()
        (self.rules_dir / "sub" / "nested.md").write_text("# 嵌套\n", encoding="utf-8")

        rules, issues = discover_rules(self.rules_dir)
        self.assertEqual([r.name for r in rules], ["style", "tests"])
        self.assertEqual(issues, [])
        self.assertEqual(rules[0].description, "代码风格")
        self.assertIn("用 4 空格缩进", rules[0].body)
        self.assertNotIn("description", rules[0].body)
        self.assertEqual(rules[1].description, "")
        self.assertTrue(rules[1].body.startswith("# 测试"))

    def test_missing_dir_is_not_an_error(self) -> None:
        self.assertEqual(discover_rules(self.rules_dir), ([], []))

    def test_bad_files_become_issues(self) -> None:
        write_rule(self.root, "unclosed", "---\ndescription: x\n")
        write_rule(self.root, "empty", "---\ndescription: x\n---\n\n\n")
        (self.rules_dir / "binary.md").write_bytes(b"\xff\xfe\x00binary")
        write_rule(self.root, "good", "# 正常\n\n内容\n")

        rules, issues = discover_rules(self.rules_dir)
        self.assertEqual([r.name for r in rules], ["good"])
        self.assertEqual(len(issues), 3)
        reasons = {issue.path.name: issue.reason for issue in issues}
        self.assertIn("frontmatter", reasons["unclosed.md"])
        self.assertIn("正文为空", reasons["empty.md"])
        self.assertIn("UTF-8", reasons["binary.md"])

    def test_long_body_is_truncated_with_notice(self) -> None:
        write_rule(self.root, "long", "x" * (MAX_RULE_CHARS + 200))
        rule = load_rule(self.rules_dir / "long.md")
        self.assertTrue(rule.truncated)
        self.assertEqual(len(rule.body), MAX_RULE_CHARS + len("\n\n（正文超过 8000 字符，已截断）"))
        self.assertIn("已截断", rule.body)

    def test_parse_rule_text(self) -> None:
        meta, body = parse_rule_text("---\ndescription: '带引号'\nother: 1\n---\n\n正文")
        self.assertEqual(meta["description"], "带引号")
        self.assertEqual(body, "正文")
        self.assertEqual(parse_rule_text("# 纯 Markdown\n\n内容")[0], {})
        with self.assertRaises(RuleParseError):
            parse_rule_text("---\ndescription: x\n没有结束标记")

    def test_validate_rule_name(self) -> None:
        self.assertEqual(validate_rule_name(" code-style "), "code-style")
        self.assertEqual(validate_rule_name("code-style.md"), "code-style")
        self.assertEqual(validate_rule_name("前端规范"), "前端规范")
        for bad in ("", "   ", "../evil", "a/b", "a\\b", "a b", "a.b", "x" * 65, ".hidden"):
            with self.assertRaises(RuleNameError, msg=bad):
                validate_rule_name(bad)

    def test_workspace_rules_dir_is_inside_project_store(self) -> None:
        self.assertEqual(
            workspace_rules_dir(self.root),
            self.root / ".free-code-monkey" / "rules",
        )

    def test_discover_rules_marks_scope(self) -> None:
        user_rules = Path(self._tmp.name) / "user-rules"
        write_user_rule(user_rules, "global-style", "# 全局\n\n个人规范\n")
        write_user_rule(user_rules, "broken", "---\ndescription: x\n")
        rules, issues = discover_rules(user_rules, SCOPE_USER)
        self.assertEqual([r.name for r in rules], ["global-style"])
        self.assertEqual(rules[0].scope, SCOPE_USER)
        self.assertEqual([i.scope for i in issues], [SCOPE_USER])

        project_rules, _ = discover_rules(self.rules_dir)
        self.assertEqual(project_rules, [])

    def test_default_user_rules_dir_is_app_data_rules(self) -> None:
        path = default_user_rules_dir()
        self.assertEqual(path.name, RULES_DIR_NAME)
        self.assertIn("FreeCodeMonkey", str(path))
        if os.name == "nt":
            with patch.dict(os.environ, {"APPDATA": str(self.root)}):
                self.assertEqual(
                    default_user_rules_dir(),
                    self.root / "FreeCodeMonkey" / "FreeCodeMonkey" / RULES_DIR_NAME,
                )


class RuleStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "workspace"
        self.root.mkdir()
        self.rules_dir = workspace_rules_dir(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_create_save_delete_round_trip(self) -> None:
        path = create_rule(self.rules_dir, "style", "# 规范\n\n用 4 空格\n")
        self.assertEqual(path, self.rules_dir / "style.md")
        self.assertTrue(path.read_text(encoding="utf-8").endswith("\n"))
        self.assertNotEqual(path, workspace_store_path(self.root))

        save_rule(
            self.rules_dir,
            "style",
            "---\ndescription: 新版\n---\n\n# 新版规范\n\n用 2 空格\n",
        )
        rule = load_rule(path)
        self.assertEqual(rule.description, "新版")
        self.assertIn("用 2 空格", rule.body)

        registry = RuleRegistry(self.root, user_dir=self.root.parent / "user-rules")
        self.assertEqual([r.name for r in registry.enabled], ["style"])
        delete_rule(self.rules_dir, "style")
        self.assertFalse(path.exists())
        registry.refresh()
        self.assertEqual(registry.rules, [])

    def test_store_rejects_bad_names_and_empty_content(self) -> None:
        with self.assertRaises(RuleStoreError):
            create_rule(self.rules_dir, "../evil", "# x\n\n内容\n")
        with self.assertRaises(RuleStoreError):
            create_rule(self.rules_dir, "a b", "# x\n\n内容\n")
        with self.assertRaises(RuleStoreError):
            create_rule(self.rules_dir, "empty", "   \n")
        with self.assertRaises(RuleStoreError):
            create_rule(self.rules_dir, "fm", "---\ndescription: x\n---\n")
        create_rule(self.rules_dir, "dup", "# 重复\n\n内容\n")
        with self.assertRaises(RuleStoreError):
            create_rule(self.rules_dir, "dup", "# 重复\n\n内容\n")
        with self.assertRaises(RuleStoreError):
            save_rule(self.rules_dir, "missing", "# 不存在\n\n内容\n")
        with self.assertRaises(RuleStoreError):
            delete_rule(self.rules_dir, "missing")
        # 不合法名字不会在目录外落盘
        self.assertFalse((self.root.parent / "evil.md").exists())
        self.assertEqual(sorted(p.name for p in self.rules_dir.iterdir()), ["dup.md"])

    def test_sessions_file_and_rule_files_are_separate(self) -> None:
        path = create_rule(self.rules_dir, "style", "# 规范\n\n内容\n")
        sessions = workspace_store_path(self.root)
        self.assertEqual(sessions, self.root / ".free-code-monkey" / "sessions.json")
        self.assertNotEqual(path, sessions)
        self.assertFalse(sessions.exists())
        self.assertEqual(path.parent, self.rules_dir)


class RuleRegistryTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "workspace"
        self.root.mkdir()
        self.user_dir = Path(self._tmp.name) / "user-rules"
        write_rule(self.root, "alpha", "# Alpha\n\n第一条约定\n")
        write_rule(self.root, "beta", "# Beta\n\n第二条约定\n")
        write_rule(self.root, "gamma", "# Gamma\n\n第三条约定\n")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _registry(self, **kwargs) -> RuleRegistry:
        kwargs.setdefault("user_dir", self.user_dir)
        return RuleRegistry(self.root, **kwargs)

    def test_rules_text_injects_enabled_rules_in_order(self) -> None:
        registry = self._registry()
        text = registry.rules_text()
        self.assertTrue(text.startswith("# 项目规则"))
        self.assertIn(".free-code-monkey/rules/", text)
        self.assertNotIn(GLOBAL_RULES_HEADER, text)
        self.assertLess(text.index("## alpha"), text.index("## beta"))
        self.assertLess(text.index("## beta"), text.index("## gamma"))
        self.assertIn("第一条约定", text)

        registry = self._registry(disabled={"beta"})
        text = registry.rules_text()
        self.assertNotIn("## beta", text)
        self.assertIn("## alpha", text)
        self.assertIn("## gamma", text)

        self.assertEqual(
            self._registry(disabled={"alpha", "beta", "gamma"}).rules_text(), ""
        )

    def test_rules_text_respects_total_budget_and_rule_count(self) -> None:
        for index in range(5):
            write_rule(self.root, f"big-{index}", "x" * 7_000)
        registry = self._registry()
        # alpha/beta/gamma 在前，接着 big-0..：总长超过 24k 后不再加载
        text = registry.rules_text()
        self.assertIn("## big-0", text)
        self.assertIn("另有", text)
        self.assertIn("未加载", text)
        self.assertNotIn("## big-4", text)
        self.assertLessEqual(len(text), 24_500)

        with patch("app.rules.registry.MAX_RULES", 2):
            limited = registry.rules_text()
        self.assertEqual(limited.count("\n## "), 2)
        self.assertIn("另有 6 条", limited)

    def test_refresh_switches_workspace_and_disabled(self) -> None:
        registry = self._registry()
        other = Path(self._tmp.name) / "other"
        other.mkdir()
        write_rule(other, "other-rule", "# 其他\n\n别处约定\n")
        registry.refresh(workspace_root=other, disabled=set())
        self.assertEqual([r.name for r in registry.enabled], ["other-rule"])
        self.assertEqual(registry.workspace_dir, workspace_rules_dir(other))
        registry.refresh(disabled={"other-rule"})
        self.assertEqual(registry.enabled, [])
        self.assertEqual(registry.rules_text(), "")

    def test_global_rules_are_appended_after_project_rules(self) -> None:
        write_user_rule(
            self.user_dir, "global-one", "---\ndescription: 全局偏好\n---\n\n个人全局约定\n"
        )
        registry = self._registry()
        self.assertEqual(registry.user_dir, self.user_dir)
        names = [r.name for r in registry.rules]
        self.assertEqual(names, ["alpha", "beta", "gamma", "global-one"])
        self.assertEqual(registry.get("global-one").scope, SCOPE_USER)
        self.assertEqual(registry.get("alpha").scope, SCOPE_PROJECT)
        text = registry.rules_text()
        self.assertLess(text.index("# 项目规则"), text.index("# 全局规则"))
        self.assertIn("个人全局约定", text)
        self.assertIn("对所有工作区生效", text)
        self.assertEqual(
            [r.name for r in registry.rules_for(SCOPE_USER)], ["global-one"]
        )

    def test_only_global_rules_produces_global_section_only(self) -> None:
        empty_root = Path(self._tmp.name) / "empty"
        empty_root.mkdir()
        write_user_rule(self.user_dir, "global-one", "# 全局\n\n只有全局规则\n")
        registry = RuleRegistry(empty_root, user_dir=self.user_dir)
        text = registry.rules_text()
        self.assertTrue(text.startswith("# 全局规则"))
        self.assertNotIn("# 项目规则", text)
        self.assertIn("只有全局规则", text)
        self.assertEqual(registry.workspace_dir, workspace_rules_dir(empty_root))

    def test_project_rule_shadows_same_name_global_rule(self) -> None:
        write_user_rule(self.user_dir, "alpha", "# Alpha 全局\n\n全局版内容\n")
        write_user_rule(self.user_dir, "global-only", "# 全局\n\n全局独有\n")
        registry = self._registry(disabled=set())
        self.assertEqual(registry.overridden, ["alpha"])
        self.assertIn("第一条约定", registry.get("alpha").body)
        self.assertNotIn("全局版内容", registry.get("alpha").body)
        self.assertNotIn("全局版内容", registry.rules_text())
        self.assertIn("全局独有", registry.rules_text())
        # 全局目录里原文件还在、仍可在全局范围列表里看到
        self.assertEqual(
            [r.name for r in registry.rules_for(SCOPE_USER)], ["alpha", "global-only"]
        )
        self.assertEqual([r.name for r in registry.rules], ["alpha", "beta", "gamma", "global-only"])

    def test_disabled_global_rule_is_filtered(self) -> None:
        write_user_rule(self.user_dir, "global-one", "# 全局\n\n全局约定\n")
        registry = self._registry(disabled={"global-one"})
        self.assertNotIn("# 全局规则", registry.rules_text())
        self.assertEqual([r.name for r in registry.enabled], ["alpha", "beta", "gamma"])
        # 停用名单按名字生效，文件仍然在全局目录里
        self.assertTrue((self.user_dir / "global-one.md").is_file())

    def test_budget_and_count_span_both_scopes(self) -> None:
        write_user_rule(self.user_dir, "global-one", "# 全局\n\n全局约定\n")
        registry = self._registry()
        with patch("app.rules.registry.MAX_RULES", 3):
            text = registry.rules_text()
        # 项目 3 条已占满 3 条上限，全局规则不再加载
        self.assertEqual(text.count("\n## "), 3)
        self.assertNotIn("# 全局规则", text)
        self.assertIn("另有 1 条", text)

        with patch("app.rules.registry.MAX_RULES_CHARS", 1_200):
            write_user_rule(self.user_dir, "big-global", "y" * 1_500)
            registry.refresh()
            text = registry.rules_text()
            self.assertNotIn("## big-global", text)
            self.assertIn("未加载", text)

    def test_refresh_switches_user_dir(self) -> None:
        write_user_rule(self.user_dir, "global-old", "# 旧全局\n\n旧内容\n")
        other_user = Path(self._tmp.name) / "other-user-rules"
        write_user_rule(other_user, "global-new", "# 新全局\n\n新内容\n")
        registry = self._registry()
        self.assertIn("旧内容", registry.rules_text())
        registry.refresh(user_dir=other_user, disabled=set())
        self.assertEqual(registry.user_dir, other_user)
        self.assertIn("新内容", registry.rules_text())
        self.assertNotIn("旧内容", registry.rules_text())
        self.assertEqual(registry.overridden, [])

    def test_parse_and_dump_disabled(self) -> None:
        self.assertEqual(parse_disabled(dump_disabled({"a", "b"})), {"a", "b"})
        self.assertEqual(parse_disabled("not json"), set())
        self.assertEqual(parse_disabled('{"x": 1}'), set())
        self.assertEqual(parse_disabled('["a", 3, "", null]'), {"a"})


class RuleRuntimeTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "workspace"
        self.root.mkdir()
        self.user_dir = Path(self._tmp.name) / "user-rules"
        write_rule(self.root, "style", "# 规范\n\n缩进用 4 个空格\n")
        self.registry = RuleRegistry(self.root, user_dir=self.user_dir)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_runtime_injects_project_rules_before_skill_catalog(self) -> None:
        model = ScriptedChatModel(responses=[AIMessage(content="完成")])
        runtime = AgentRuntime(
            model,
            Workspace(self.root),
            AllowAll(),
            skill_catalog="## 可用 Skills\n- `demo` — 说明",
            project_rules=self.registry.rules_text(),
        )
        runtime.run("任务")
        system_text = model.received_messages[0][0].content
        self.assertTrue(system_text.startswith(BUILD_PROMPT[:20]))
        self.assertIn("\n# 项目规则\n\n以下规则来自项目目录", system_text)
        self.assertIn("缩进用 4 个空格", system_text)
        self.assertLess(
            system_text.index("以下规则来自项目目录"),
            system_text.index("## 可用 Skills"),
        )

    def test_runtime_without_rules_keeps_prompt_unchanged(self) -> None:
        model = ScriptedChatModel(responses=[AIMessage(content="完成")])
        runtime = AgentRuntime(model, Workspace(self.root), AllowAll())
        runtime.run("任务")
        system_text = model.received_messages[0][0].content
        self.assertNotIn("以下规则来自项目目录", system_text)
        self.assertNotIn("缩进用 4 个空格", system_text)

    def test_plan_mode_also_receives_project_rules(self) -> None:
        model = ScriptedChatModel(responses=[AIMessage(content="计划")])
        runtime = AgentRuntime(
            model,
            Workspace(self.root, read_only=True),
            AllowAll(),
            mode="plan",
            project_rules=self.registry.rules_text(),
        )
        runtime.run("规划任务")
        system_text = model.received_messages[0][0].content
        self.assertIn("以下规则来自项目目录", system_text)
        self.assertIn("缩进用 4 个空格", system_text)

    def test_runtime_injects_global_rules_after_project_rules(self) -> None:
        write_user_rule(self.user_dir, "personal", "# 个人\n\n回答用中文并给验证命令\n")
        registry = RuleRegistry(self.root, user_dir=self.user_dir)
        model = ScriptedChatModel(responses=[AIMessage(content="完成")])
        runtime = AgentRuntime(
            model,
            Workspace(self.root),
            AllowAll(),
            project_rules=registry.rules_text(),
        )
        runtime.run("任务")
        system_text = model.received_messages[0][0].content
        self.assertIn("缩进用 4 个空格", system_text)
        self.assertIn("回答用中文并给验证命令", system_text)
        self.assertLess(
            system_text.index("# 项目规则"),
            system_text.index("# 全局规则"),
        )


class RuleSettingsPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.base = base
        self.root = base / "workspace"
        self.root.mkdir()
        write_rule(self.root, "code-style", "# 规范\n\n用 4 空格\n")
        write_rule(self.root, "tests", "# 测试\n\n改完跑 unittest\n")
        qsettings = QSettings(str(base / "settings.ini"), QSettings.Format.IniFormat)
        self.settings = Settings(qsettings)
        self.settings.workspace_root = str(self.root)
        self.user_dir = base / "user-rules"
        self.registry = RuleRegistry(self.root, user_dir=self.user_dir)
        self.skills = SkillRegistry(self.root, user_dir=base / "user-skills")
        self.mcp = McpClientManager()

    def tearDown(self) -> None:
        self.mcp.close_all()
        self._tmp.cleanup()

    def _dialog(self, initial_page: str = "") -> SettingsDialog:
        return SettingsDialog(
            ProviderManager(self.settings),
            self.mcp,
            self.settings,
            registry=self.skills,
            initial_page=initial_page,
            rules_registry=self.registry,
        )

    def _select(self, page, name: str) -> None:
        for index in range(page._list.count()):
            if page._list.item(index).data(Qt.ItemDataRole.UserRole) == name:
                page._list.setCurrentRow(index)
                return
        raise AssertionError(f"列表里没有 {name}")

    def test_dialog_has_five_tabs_with_rules_page(self) -> None:
        dialog = self._dialog()
        self.assertEqual(dialog._tabs.count(), 5)
        self.assertEqual(dialog._tabs.tabText(2), "Skills")
        self.assertEqual(dialog._tabs.tabText(3), "规则")
        self.assertEqual(dialog._tabs.tabText(4), "外观")
        dialog.close()

        direct = self._dialog("rules")
        self.assertEqual(direct._tabs.currentIndex(), 3)
        direct.close()

    def test_page_lists_rules_and_directory(self) -> None:
        dialog = self._dialog()
        page = dialog._rules_page
        self.assertEqual(page._scope, SCOPE_PROJECT)
        self.assertEqual(page._list.count(), 2)
        labels = [page._list.item(i).text() for i in range(2)]
        self.assertTrue(any("code-style" in text for text in labels))
        self.assertTrue(any("tests" in text for text in labels))
        self.assertIn(str(self.registry.workspace_dir), page._paths_label.text())
        self.assertNotIn(str(self.registry.user_dir), page._paths_label.text())
        self.assertIn("项目规则目录：", page._paths_label.text())
        self.assertIn("（2 条规则，2 条启用）", page._paths_label.text())
        self.assertIn("用 4 空格", page._editor.toPlainText())

        page._scope_combo.setCurrentIndex(1)
        self.assertIn(str(self.registry.user_dir), page._paths_label.text())
        self.assertNotIn(str(self.registry.workspace_dir), page._paths_label.text())
        self.assertIn("全局规则目录：", page._paths_label.text())
        self.assertIn("（0 条规则，0 条启用）", page._paths_label.text())
        dialog.close()

    def test_invalid_rule_is_reported(self) -> None:
        write_rule(self.root, "broken", "---\ndescription: x\n")
        self.registry.refresh()
        dialog = self._dialog()
        page = dialog._rules_page
        self.assertFalse(page._issues_label.isHidden())
        self.assertIn("broken.md", page._issues_label.text())
        self.assertEqual(page._list.count(), 2)
        dialog.close()

    def test_unchecking_persists_disabled_state(self) -> None:
        dialog = self._dialog()
        page = dialog._rules_page
        for index in range(page._list.count()):
            item = page._list.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == "tests":
                item.setCheckState(Qt.CheckState.Unchecked)
        dialog.accept()
        self.assertIn("tests", self.settings.disabled_rules_json)
        self.assertEqual([r.name for r in self.registry.enabled], ["code-style"])
        self.assertNotIn("改完跑 unittest", self.registry.rules_text())
        dialog.close()

    def test_new_rule_creates_file_in_project_dir(self) -> None:
        dialog = self._dialog()
        page = dialog._rules_page
        with patch(
            "app.ui.dialogs.rules_page.QInputDialog.getText",
            return_value=("release", True),
        ):
            page._on_new()
        path = workspace_rules_dir(self.root) / "release.md"
        self.assertTrue(path.is_file())
        self.assertNotEqual(path, workspace_store_path(self.root))
        self.assertEqual(page._list.count(), 3)
        self.assertEqual(page._current_name(), "release")
        self.assertIn("# release", page._editor.toPlainText())
        self.assertIn("已新建规则 release", page._hint.text())
        dialog.close()

    def test_new_rule_rejects_invalid_or_duplicate_name(self) -> None:
        dialog = self._dialog()
        page = dialog._rules_page
        with patch(
            "app.ui.dialogs.rules_page.QInputDialog.getText",
            return_value=("../evil", True),
        ):
            page._on_new()
        self.assertIn("无法新建规则", page._hint.text())
        self.assertFalse((self.root.parent / "evil.md").exists())
        with patch(
            "app.ui.dialogs.rules_page.QInputDialog.getText",
            return_value=("code-style", True),
        ):
            page._on_new()
        self.assertIn("规则已存在", page._hint.text())
        self.assertEqual(page._list.count(), 2)
        dialog.close()

    def test_edit_and_save_writes_file(self) -> None:
        dialog = self._dialog()
        page = dialog._rules_page
        self._select(page, "code-style")
        page._editor.setPlainText(
            "---\ndescription: 新版规范\n---\n\n# 规范\n\n用 2 空格\n"
        )
        page._on_save()
        text = (workspace_rules_dir(self.root) / "code-style.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("用 2 空格", text)
        self.assertEqual(self.registry.get("code-style").description, "新版规范")
        self.assertIn("用 2 空格", self.registry.get("code-style").body)
        self.assertIn("已保存规则 code-style", page._hint.text())
        self.assertIn("新版规范", page._list.currentItem().text())
        dialog.close()

    def test_save_rejects_empty_body_and_keeps_file(self) -> None:
        dialog = self._dialog()
        page = dialog._rules_page
        self._select(page, "code-style")
        path = workspace_rules_dir(self.root) / "code-style.md"
        original = path.read_text(encoding="utf-8")
        page._editor.setPlainText("---\ndescription: 只有头\n---\n\n")
        page._on_save()
        self.assertIn("保存失败", page._hint.text())
        self.assertIn("正文为空", page._hint.text())
        self.assertEqual(path.read_text(encoding="utf-8"), original)
        self.assertIn("用 4 空格", self.registry.get("code-style").body)
        dialog.close()

    def test_delete_rule_removes_file(self) -> None:
        dialog = self._dialog()
        page = dialog._rules_page
        self._select(page, "code-style")
        path = workspace_rules_dir(self.root) / "code-style.md"

        with patch(
            "app.ui.dialogs.rules_page.QMessageBox.question",
            return_value=QMessageBox.StandardButton.No,
        ):
            page._on_delete()
        self.assertTrue(path.is_file())

        with patch(
            "app.ui.dialogs.rules_page.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            page._on_delete()
        self.assertFalse(path.exists())
        self.assertEqual(page._list.count(), 1)
        self.assertIn("已删除规则 code-style", page._hint.text())
        dialog.close()

    def test_rescan_and_reload(self) -> None:
        dialog = self._dialog()
        page = dialog._rules_page
        before = self.settings.disabled_rules_json
        write_rule(self.root, "zz", "# ZZ\n\n新约定\n")
        page._on_rescan()
        self.assertEqual(page._list.count(), 3)
        self.assertEqual(self.settings.disabled_rules_json, before)
        self.assertIn("已重新扫描：3 条规则", page._hint.text())

        # 外部变更 + 未提交勾选 + 未保存编辑：reload 不能丢勾选，也不能覆盖编辑器
        self._select(page, "code-style")
        page._list.currentItem().setCheckState(Qt.CheckState.Unchecked)
        page._editor.setPlainText("尚未保存的修改")
        page._editor.document().setModified(True)
        write_rule(self.root, "extra", "# Extra\n\n再加一条\n")
        self.registry.refresh()
        page.reload()
        self.assertEqual(page._list.count(), 4)
        self.assertEqual(page._editor.toPlainText(), "尚未保存的修改")
        self._select(page, "code-style")
        self.assertEqual(page._list.currentItem().checkState(), Qt.CheckState.Unchecked)
        dialog.close()

    def test_open_dir_is_outside_file_tree_but_created(self) -> None:
        dialog = self._dialog()
        page = dialog._rules_page
        self.assertTrue(workspace_rules_dir(self.root).is_dir())
        with patch("app.ui.dialogs.rules_page.QDesktopServices.openUrl"):
            page._on_open_dir()
        self.assertTrue(workspace_rules_dir(self.root).is_dir())
        dialog.close()

    def test_global_scope_lists_and_cruds_global_rule(self) -> None:
        write_user_rule(
            self.user_dir,
            "global-style",
            "---\ndescription: 个人风格\n---\n\n# 偏好\n\n回答简洁\n",
        )
        self.registry.refresh()
        dialog = self._dialog()
        page = dialog._rules_page
        page._scope_combo.setCurrentIndex(1)
        self.assertEqual(page._scope, SCOPE_USER)
        self.assertEqual(page._list.count(), 1)
        self.assertEqual(page._current_name(), "global-style")
        self.assertIn("回答简洁", page._editor.toPlainText())
        label = page._paths_label.text()
        self.assertIn(f"全局规则目录：{self.user_dir}", label)
        self.assertIn("（1 条规则，1 条启用）", label)

        with patch(
            "app.ui.dialogs.rules_page.QInputDialog.getText",
            return_value=("global-new", True),
        ):
            page._on_new()
        self.assertTrue((self.user_dir / "global-new.md").is_file())
        self.assertFalse((workspace_rules_dir(self.root) / "global-new.md").exists())
        self.assertEqual(page._current_name(), "global-new")
        self.assertEqual(page._list.count(), 2)
        self.assertIn("全局约定", page._editor.toPlainText())

        page._editor.setPlainText("# 新全局\n\n全局新内容\n")
        page._on_save()
        self.assertIn(
            "全局新内容",
            (self.user_dir / "global-new.md").read_text(encoding="utf-8"),
        )
        self.assertFalse(
            (workspace_rules_dir(self.root) / "global-new.md").exists()
        )

        self._select(page, "global-style")
        with patch(
            "app.ui.dialogs.rules_page.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ):
            page._on_delete()
        self.assertFalse((self.user_dir / "global-style.md").exists())
        self.assertTrue((workspace_rules_dir(self.root) / "code-style.md").is_file())
        self.assertEqual(page._list.count(), 1)

        with patch("app.ui.dialogs.rules_page.QDesktopServices.openUrl") as opened:
            page._on_open_dir()
        opened.assert_called_once()
        self.assertEqual(
            Path(opened.call_args.args[0].toLocalFile()), self.user_dir
        )
        dialog.close()

    def test_unchecking_global_rule_persists_disabled_state(self) -> None:
        write_user_rule(self.user_dir, "global-style", "# 偏好\n\n回答简洁\n")
        self.registry.refresh()
        dialog = self._dialog()
        page = dialog._rules_page
        page._scope_combo.setCurrentIndex(1)
        self._select(page, "global-style")
        page._list.currentItem().setCheckState(Qt.CheckState.Unchecked)
        dialog.accept()
        self.assertIn("global-style", self.settings.disabled_rules_json)
        self.assertEqual(
            [r.name for r in self.registry.enabled], ["code-style", "tests"]
        )
        self.assertNotIn("回答简洁", self.registry.rules_text())
        self.assertTrue((self.user_dir / "global-style.md").is_file())
        dialog.close()

    def test_scope_switch_preserves_unsubmitted_checks(self) -> None:
        write_user_rule(self.user_dir, "global-style", "# 偏好\n\n回答简洁\n")
        self.registry.refresh()
        dialog = self._dialog()
        page = dialog._rules_page
        self._select(page, "tests")
        page._list.currentItem().setCheckState(Qt.CheckState.Unchecked)
        page._scope_combo.setCurrentIndex(1)
        self.assertEqual(page._current_name(), "global-style")
        page._scope_combo.setCurrentIndex(0)
        self._select(page, "tests")
        self.assertEqual(
            page._list.currentItem().checkState(), Qt.CheckState.Unchecked
        )
        dialog.close()

    def test_shadowed_global_rule_is_marked_and_not_loaded(self) -> None:
        write_user_rule(self.user_dir, "code-style", "# 全局同名\n\n全局旧内容\n")
        write_user_rule(self.user_dir, "global-only", "# 全局\n\n全局独有\n")
        self.registry.refresh()
        dialog = self._dialog()
        page = dialog._rules_page
        page._scope_combo.setCurrentIndex(1)
        self.assertEqual(page._list.count(), 2)
        item = next(
            page._list.item(i)
            for i in range(2)
            if page._list.item(i).data(Qt.ItemDataRole.UserRole) == "code-style"
        )
        self.assertIn("已被项目同名规则覆盖", item.text())
        self.assertFalse(item.flags() & Qt.ItemFlag.ItemIsUserCheckable)
        label = page._paths_label.text()
        self.assertIn("同名覆盖（项目规则优先）：code-style", label)
        text = self.registry.rules_text()
        self.assertNotIn("全局旧内容", text)
        self.assertIn("全局独有", text)
        self.assertIn("用 4 空格", text)
        dialog.close()


class _Signal:
    def connect(self, slot) -> None:
        pass


class _Stub:
    result = _Signal()
    failed = _Signal()


class _Thread:
    finished = _Signal()


class _Handle:
    """替掉真实线程，让 _on_submit 只走到构造 runtime 为止。"""

    worker = _Stub()
    thread = _Thread()


class RuleWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.base = base
        self.root = base / "workspace"
        self.root.mkdir()
        self.user = base / "user"
        write_rule(self.root, "code-style", "# 规范\n\n用 4 空格\n")
        write_rule(self.root, "tests", "# 测试\n\n改完跑 unittest\n")
        self.settings = Settings(
            QSettings(str(base / "settings.ini"), QSettings.Format.IniFormat)
        )
        self.settings.workspace_root = str(self.root)
        self.mcp = McpClientManager()
        self.store_tmp = tempfile.TemporaryDirectory()
        self.factory = workspace_store_factory(Path(self.store_tmp.name))

    def tearDown(self) -> None:
        self.mcp.close_all()
        self.store_tmp.cleanup()
        self._tmp.cleanup()

    def _window(self) -> MainWindow:
        with patch(
            "app.ui.main_window.QStandardPaths.writableLocation",
            return_value=str(self.user),
        ):
            return MainWindow(self.settings, ProviderManager(self.settings), self.factory)

    def test_window_loads_rules_and_switches_workspace(self) -> None:
        window = self._window()
        try:
            self.assertEqual(
                [r.name for r in window._rules.enabled], ["code-style", "tests"]
            )
            self.assertEqual(window._rules.user_dir, self.user / "rules")
            self.assertTrue(window._rules_watcher.watching(self.user / "rules"))
            other = self.base / "other"
            other.mkdir()
            write_rule(other, "other-rule", "# 其他\n\n别处约定\n")
            window._apply_workspace(other)
            self.assertEqual([r.name for r in window._rules.enabled], ["other-rule"])
            self.assertIn("规则 1 条启用", window.statusBar().currentMessage())
            self.assertTrue(window._rules_watcher.watching(window._rules.workspace_dir))
            self.assertTrue(window._rules_watcher.watching(self.user / "rules"))
        finally:
            window.close()

    def test_window_loads_global_rules_and_keeps_them_across_workspaces(self) -> None:
        user_rules = self.user / "rules"
        write_user_rule(user_rules, "global-pref", "# 全局偏好\n\n统一用中文回复\n")
        window = self._window()
        try:
            self.assertEqual(
                [r.name for r in window._rules.enabled],
                ["code-style", "tests", "global-pref"],
            )
            other = self.base / "other"
            other.mkdir()
            window._apply_workspace(other)
            # 新工作区没有项目规则，全局规则仍然生效
            self.assertEqual([r.name for r in window._rules.enabled], ["global-pref"])
            self.assertIn("统一用中文回复", window._rules.rules_text())
            self.assertIn("规则 1 条启用", window.statusBar().currentMessage())
            self.assertTrue(window._rules_watcher.watching(user_rules))
        finally:
            window.close()

    def test_disabled_rules_are_loaded_on_start(self) -> None:
        self.settings.disabled_rules_json = dump_disabled({"tests"})
        window = self._window()
        try:
            self.assertEqual([r.name for r in window._rules.enabled], ["code-style"])
            self.assertNotIn("改完跑 unittest", window._rules.rules_text())
        finally:
            window.close()

    def test_submit_passes_project_rules_to_runtime(self) -> None:
        config = ProviderConfig(
            id="p1",
            type="openai_compatible",
            values={"name": "fake", "api_key": "sk-test", "model": "fake-model"},
        )
        self.settings.providers_json = ProviderStore.dumps([config])
        self.settings.active_provider_id = "p1"
        window = self._window()
        try:
            captured: dict = {}

            class FakeRuntime:
                def __init__(self, *args, **kwargs) -> None:
                    captured["kwargs"] = kwargs

                def run(self, *args, **kwargs):
                    return []

                def cancel(self) -> None:
                    pass

                usage = None
                changes: list = []

            window._manager.build_model = lambda cfg, effort="": object()
            with patch("app.ui.main_window.AgentRuntime", FakeRuntime), patch(
                "app.ui.main_window.run_in_thread", return_value=_Handle()
            ):
                window._on_submit("实现功能")

            project_rules = captured["kwargs"]["project_rules"]
            self.assertIn("# 项目规则", project_rules)
            self.assertIn("用 4 空格", project_rules)
            self.assertIn("改完跑 unittest", project_rules)
            window._finish_task("就绪")
        finally:
            window._active_handles.clear()
            window.close()

    def test_submit_passes_global_rules_to_runtime(self) -> None:
        write_user_rule(self.user / "rules", "global-pref", "# 全局\n\n统一用中文回复\n")
        config = ProviderConfig(
            id="p1",
            type="openai_compatible",
            values={"name": "fake", "api_key": "sk-test", "model": "fake-model"},
        )
        self.settings.providers_json = ProviderStore.dumps([config])
        self.settings.active_provider_id = "p1"
        window = self._window()
        try:
            captured: dict = {}

            class FakeRuntime:
                def __init__(self, *args, **kwargs) -> None:
                    captured["kwargs"] = kwargs

                def run(self, *args, **kwargs):
                    return []

                def cancel(self) -> None:
                    pass

                usage = None
                changes: list = []

            window._manager.build_model = lambda cfg, effort="": object()
            with patch("app.ui.main_window.AgentRuntime", FakeRuntime), patch(
                "app.ui.main_window.run_in_thread", return_value=_Handle()
            ):
                window._on_submit("实现功能")

            text = captured["kwargs"]["project_rules"]
            self.assertIn("# 项目规则", text)
            self.assertIn("# 全局规则", text)
            self.assertIn("统一用中文回复", text)
            self.assertLess(text.index("# 项目规则"), text.index("# 全局规则"))
            window._finish_task("就绪")
        finally:
            window._active_handles.clear()
            window.close()

    def test_rules_watcher_tracks_directory_and_markdown_files(self) -> None:
        watcher = RulesWatcher([workspace_rules_dir(self.root)])
        try:
            self.assertTrue(workspace_rules_dir(self.root).is_dir())
            self.assertTrue(watcher.watching(workspace_rules_dir(self.root)))
            self.assertTrue(
                watcher.watching(workspace_rules_dir(self.root) / "code-style.md")
            )
            self.assertFalse(watcher.watching(workspace_rules_dir(self.root) / "x.txt"))
            other = workspace_rules_dir(self.base / "other")
            watcher.set_dirs([other])
            self.assertTrue(other.is_dir())
            self.assertTrue(watcher.watching(other))
            self.assertFalse(watcher.watching(workspace_rules_dir(self.root)))
        finally:
            watcher.stop()
            watcher.deleteLater()


if __name__ == "__main__":
    unittest.main(verbosity=2)
