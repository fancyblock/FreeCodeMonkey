"""Skills 核心模块：解析、发现、路径安全、清单与工具。

不依赖模型与 Qt。运行：.venv\\Scripts\\python.exe tests\\test_skills.py
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.skills import (
    MAX_SKILL_CHARS,
    SkillParseError,
    SkillRegistry,
    catalog_text,
    dump_disabled,
    load_skill,
    parse_disabled,
    parse_frontmatter,
    workspace_skills_dir,
)
from app.skills.tools import MAX_ACTIVE_SKILLS, build_skill_tools


def make_skill(
    base: Path,
    name: str,
    *,
    description: str = "用于测试的技能",
    body: str = "按步骤执行：先读代码，再改动。",
    resources: dict[str, str] | None = None,
    frontmatter: str | None = None,
) -> Path:
    directory = base / name
    directory.mkdir(parents=True, exist_ok=True)
    header = frontmatter or f"---\nname: {name}\ndescription: {description}\n---"
    (directory / "SKILL.md").write_text(f"{header}\n\n{body}\n", encoding="utf-8")
    for rel, content in (resources or {}).items():
        target = directory / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return directory


class FrontmatterTest(unittest.TestCase):
    def test_basic(self) -> None:
        meta, body = parse_frontmatter(
            "---\nname: review\ndescription: 代码审查规范\n---\n\n## 步骤\n读代码\n"
        )
        self.assertEqual(meta["name"], "review")
        self.assertEqual(meta["description"], "代码审查规范")
        self.assertEqual(body, "## 步骤\n读代码")

    def test_folded_block_and_list(self) -> None:
        meta, _ = parse_frontmatter(
            "---\n"
            "name: review\n"
            "description: >-\n"
            "  第一行描述\n"
            "  第二行描述\n"
            "allowed-tools: [read_file, grep]\n"
            "---\n\n正文\n"
        )
        self.assertEqual(meta["description"], "第一行描述 第二行描述")
        self.assertEqual(meta["allowed-tools"], "read_file, grep")

    def test_bom_and_crlf(self) -> None:
        meta, body = parse_frontmatter("\ufeff---\r\nname: review\r\ndescription: d\r\n---\r\n正文\r\n")
        self.assertEqual(meta["name"], "review")
        self.assertEqual(body, "正文")

    def test_quoted_scalar(self) -> None:
        meta, _ = parse_frontmatter('---\nname: review\ndescription: "带: 冒号"\n---\n正文\n')
        self.assertEqual(meta["description"], "带: 冒号")

    def test_missing_delimiters(self) -> None:
        with self.assertRaises(SkillParseError):
            parse_frontmatter("name: review\ndescription: 没有 frontmatter\n")
        with self.assertRaises(SkillParseError):
            parse_frontmatter("---\nname: review\n\n正文没有结束标记\n")

    def test_load_validates_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cases = [
                ("缺少 name", "---\ndescription: d\n---\n正文"),
                ("name 不合法", "---\nname: Bad_Name\ndescription: d\n---\n正文"),
                ("目录名不一致", "---\nname: other\ndescription: d\n---\n正文"),
                ("缺少 description", "---\nname: review\n---\n正文"),
                ("正文为空", "---\nname: review\ndescription: d\n---\n"),
            ]
            for label, text in cases:
                with self.subTest(label=label):
                    directory = base / "review"
                    directory.mkdir(exist_ok=True)
                    (directory / "SKILL.md").write_text(text, encoding="utf-8")
                    with self.assertRaises(SkillParseError):
                        load_skill(directory, "workspace")

    def test_body_truncated_with_notice(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = make_skill(Path(tmp), "review", body="x" * (MAX_SKILL_CHARS + 500))
            skill = load_skill(directory, "workspace")
            self.assertTrue(skill.truncated)
            self.assertLessEqual(len(skill.body), MAX_SKILL_CHARS + 60)
            self.assertIn("已截断", skill.body)


class DiscoveryTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.user = self.root / "user"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_missing_dirs_are_empty(self) -> None:
        registry = SkillRegistry(self.workspace, user_dir=self.user)
        self.assertEqual(registry.skills, [])
        self.assertEqual(registry.issues, [])
        self.assertEqual(catalog_text(registry.enabled), "")
        self.assertEqual(registry.build_tools(), [])
        self.assertFalse(workspace_skills_dir(self.workspace).exists())

    def test_bad_skill_becomes_issue_without_breaking_others(self) -> None:
        make_skill(workspace_skills_dir(self.workspace), "good")
        bad = workspace_skills_dir(self.workspace) / "bad"
        bad.mkdir(parents=True)
        (bad / "SKILL.md").write_text("没有 frontmatter", encoding="utf-8")
        registry = SkillRegistry(self.workspace, user_dir=self.user)
        self.assertEqual([s.name for s in registry.skills], ["good"])
        self.assertEqual(len(registry.issues), 1)
        self.assertIn("frontmatter", registry.issues[0].reason)

    def test_workspace_overrides_user_and_records_it(self) -> None:
        make_skill(self.user, "review", body="用户级版本")
        make_skill(self.user, "global-only")
        make_skill(workspace_skills_dir(self.workspace), "review", body="工作区版本")
        registry = SkillRegistry(self.workspace, user_dir=self.user)
        self.assertEqual([s.name for s in registry.skills], ["global-only", "review"])
        self.assertEqual(registry.get("review").body, "工作区版本")
        self.assertEqual(registry.get("review").scope, "workspace")
        self.assertEqual(registry.overridden, ["review"])

    def test_disabled_roundtrip(self) -> None:
        make_skill(workspace_skills_dir(self.workspace), "review")
        make_skill(self.user, "deploy")
        raw = dump_disabled({"workspace:review"})
        self.assertEqual(parse_disabled(raw), {"workspace:review"})
        self.assertEqual(parse_disabled("{坏数据"), set())
        registry = SkillRegistry(self.workspace, user_dir=self.user, disabled=parse_disabled(raw))
        self.assertEqual([s.name for s in registry.enabled], ["deploy"])
        self.assertIsNone(registry.get("review"))
        self.assertEqual(len(registry.build_tools()), 2)  # 仍有 skill，两个工具照常注册

    def test_refresh_picks_up_new_skill(self) -> None:
        registry = SkillRegistry(self.workspace, user_dir=self.user)
        self.assertEqual(registry.skills, [])
        make_skill(workspace_skills_dir(self.workspace), "later")
        registry.refresh()
        self.assertEqual([s.name for s in registry.skills], ["later"])


class ResourceTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        directory = Path(self._tmp.name)
        self.registry = SkillRegistry(
            directory / "workspace",
            user_dir=directory / "user",
        )
        self.skill_dir = make_skill(
            workspace_skills_dir(directory / "workspace"),
            "review",
            resources={"references/guide.md": "# 指南\n先跑测试\n", "references/data.json": "{}"},
        )
        self.registry.refresh()
        self.skill = self.registry.get("review")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_listing_and_read(self) -> None:
        self.assertIn("references/guide.md", self.skill.resources)
        self.assertNotIn("SKILL.md", self.skill.resources)
        text = self.skill.read_resource("references/guide.md")
        self.assertIn("# review/references/guide.md", text)
        self.assertIn("先跑测试", text)

    def test_rejects_escape_and_unsupported_types(self) -> None:
        for path in ("../secret.md", "references/../../secret.md", "/etc/passwd", "guide.exe", "missing.md"):
            with self.subTest(path=path):
                with self.assertRaises(Exception):
                    self.skill.read_resource(path)

    def test_absolute_windows_path_rejected(self) -> None:
        with self.assertRaises(Exception):
            self.skill.read_resource("C:/Windows/win.ini")

    def test_symlink_outside_is_rejected(self) -> None:
        outside = Path(self._tmp.name) / "outside.md"
        outside.write_text("secret", encoding="utf-8")
        link = self.skill_dir / "references" / "link.md"
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("当前环境不支持创建符号链接")
        with self.assertRaises(Exception):
            self.skill.read_resource("references/link.md")


class ToolTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        directory = Path(self._tmp.name)
        make_skill(
            workspace_skills_dir(directory / "workspace"),
            "review",
            resources={"references/guide.md": "指南内容"},
        )
        self.registry = SkillRegistry(directory / "workspace", user_dir=directory / "user")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _tools(self) -> dict:
        return {tool.name: tool for tool in self.registry.build_tools()}

    def test_tools_are_read_only_and_pinned(self) -> None:
        tools = self._tools()
        self.assertEqual(set(tools), {"use_skill", "read_skill_file"})
        for tool in tools.values():
            self.assertFalse(tool.requires_approval)
            self.assertEqual(tool.danger, "")
            self.assertTrue(tool.pin_results)

    def test_use_skill_returns_body_and_resource_list(self) -> None:
        text = self._tools()["use_skill"].func({"name": "review"})
        self.assertIn("# Skill: review", text)
        self.assertIn("按步骤执行", text)
        self.assertIn("references/guide.md", text)
        self.assertIn("read_skill_file", text)

    def test_use_skill_unknown_name(self) -> None:
        text = self._tools()["use_skill"].func({"name": "nope"})
        self.assertTrue(text.startswith("错误："))
        self.assertIn("review", text)

    def test_active_skill_limit(self) -> None:
        directory = Path(self._tmp.name)
        for index in range(MAX_ACTIVE_SKILLS + 2):
            make_skill(workspace_skills_dir(directory / "workspace"), f"skill-{index}")
        registry = SkillRegistry(directory / "workspace", user_dir=directory / "user")
        tools = {tool.name: tool for tool in registry.build_tools()}
        use = tools["use_skill"].func
        for index in range(MAX_ACTIVE_SKILLS):
            self.assertIn("# Skill:", use({"name": f"skill-{index}"}))
        result = use({"name": f"skill-{MAX_ACTIVE_SKILLS}"})
        self.assertIn("本轮最多加载", result)
        self.assertIn("# Skill:", use({"name": "skill-0"}))  # 已加载的可以复用

    def test_read_skill_file(self) -> None:
        tools = self._tools()
        text = tools["read_skill_file"].func({"skill": "review", "path": "references/guide.md"})
        self.assertIn("指南内容", text)
        error = tools["read_skill_file"].func({"skill": "review", "path": "../escape.md"})
        self.assertTrue(error.startswith("错误："))

    def test_catalog_lists_only_enabled(self) -> None:
        registry = self.registry
        self.assertIn("`review`", registry.catalog_text())
        registry.refresh(disabled={"workspace:review"})
        self.assertEqual(registry.catalog_text(), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
