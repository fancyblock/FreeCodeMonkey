"""三期核心：frontmatter 多行列表、脚本发现与安全、权限解析与策略。

不依赖模型与 Qt（Workspace 是纯 Python）。运行：
.venv\\Scripts\\python.exe tests\\test_skills_stage3.py
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent.tools import Workspace
from app.skills import (
    EXECUTABLE_SUFFIXES,
    PROTECTED_TOOLS,
    ScriptError,
    SkillPolicy,
    SkillRegistry,
    build_policy,
    command_for,
    discover_scripts,
    parse_frontmatter,
    parse_granted,
    parse_tool_names,
    run_skill_script,
    validate_args,
    workspace_skills_dir,
)
from app.skills.catalog import selected_text
from app.skills.permissions import matches, matches_any
from app.skills.tools import build_skill_tools

AVAILABLE = [
    "read_file", "list_dir", "grep", "edit_file", "run_command",
    "use_skill", "read_skill_file", "run_skill_script",
    "mcp__filesystem__read_file", "mcp__filesystem__write_file",
]


def make_skill(
    base: Path,
    name: str,
    *,
    frontmatter: str | None = None,
    body: str = "## 指令\n按规范执行。",
    scripts: dict[str, str] | None = None,
    references: dict[str, str] | None = None,
) -> Path:
    directory = base / name
    directory.mkdir(parents=True, exist_ok=True)
    header = frontmatter or f"---\nname: {name}\ndescription: {name} 的说明\n---"
    (directory / "SKILL.md").write_text(f"{header}\n\n{body}\n", encoding="utf-8")
    for rel, content in (references or {}).items():
        target = directory / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    for rel, content in (scripts or {}).items():
        target = directory / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return directory


class MultilineFrontmatterTest(unittest.TestCase):
    def test_indented_list(self) -> None:
        meta, body = parse_frontmatter(
            "---\nname: review\ndescription: d\n"
            "allowed-tools:\n  - read_file\n  - grep\n---\n\n正文\n"
        )
        self.assertEqual(meta["allowed-tools"], "read_file, grep")
        self.assertEqual(body, "正文")

    def test_top_level_list_and_empty_key(self) -> None:
        meta, _ = parse_frontmatter(
            "---\nname: review\ndescription: d\n"
            "disallowed-tools:\n- run_command\n- edit_file\n"
            "note:\n---\n正文\n"
        )
        self.assertEqual(meta["disallowed-tools"], "run_command, edit_file")
        self.assertEqual(meta["note"], "")

    def test_single_line_and_folded_still_work(self) -> None:
        meta, _ = parse_frontmatter(
            "---\nname: review\ndescription: >-\n  第一行\n  第二行\n"
            "allowed-tools: [read_file, grep]\n---\n正文\n"
        )
        self.assertEqual(meta["description"], "第一行 第二行")
        self.assertEqual(meta["allowed-tools"], "read_file, grep")

    def test_no_permission_fields_keep_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ws"
            root.mkdir()
            make_skill(workspace_skills_dir(root), "plain")
            registry = SkillRegistry(root, user_dir=Path(tmp) / "user")
            skill = registry.get("plain")
            self.assertIsNotNone(skill)
            assert skill is not None
            self.assertEqual(skill.allowed_tools, ())
            self.assertEqual(skill.disallowed_tools, ())
            self.assertEqual(skill.scripts, ())
            self.assertFalse(skill.has_permissions)
            self.assertEqual(
                {tool.name for tool in registry.build_tools()},
                {"use_skill", "read_skill_file"},
            )
            self.assertIsNone(
                SkillPolicy(available=AVAILABLE).allowed_tool_names()
            )


class ScriptSafetyTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.root = base / "workspace"
        self.root.mkdir()
        self.user = base / "user"
        self.base = workspace_skills_dir(self.root)
        make_skill(
            self.base,
            "builder",
            frontmatter=(
                "---\nname: builder\ndescription: 构建技能\n"
                "allowed-tools:\n  - edit_file\n  - run_command\n"
                "disallowed-tools:\n  - grep\n---"
            ),
            scripts={
                "scripts/hello.py": "import sys\nprint('hello', sys.argv[1:])\n",
                "scripts/legacy.sh": "echo not-runnable\n",
            },
            references={"references/guide.md": "指南内容"},
        )
        self.registry = SkillRegistry(self.root, user_dir=self.user)
        self.skill = self.registry.get("builder")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_discovery_and_resource_split(self) -> None:
        assert self.skill is not None
        self.assertEqual(self.skill.scripts, ("scripts/hello.py",))
        self.assertEqual(self.skill.resources, ["references/guide.md"])
        self.assertNotIn("scripts/hello.py", self.skill.resources)
        self.assertTrue(EXECUTABLE_SUFFIXES)
        self.assertEqual(
            discover_scripts(self.skill.root), ("scripts/hello.py",)
        )

    def test_script_path_rejects_escape_and_bad_types(self) -> None:
        assert self.skill is not None
        for raw in (
            "../SKILL.md", "scripts/../../secret.py", "C:/Windows/x.py",
            "references/guide.md", "scripts/missing.py", "scripts/legacy.sh",
        ):
            with self.subTest(raw=raw):
                with self.assertRaises(ScriptError):
                    self.skill.script_path(raw)
        self.assertTrue(self.skill.script_path("scripts/hello.py").is_file())

    def test_validate_args(self) -> None:
        self.assertEqual(validate_args(["--flag", "值"]), ["--flag", "值"])
        for bad in (
            "one string", ["a & b"], ["a|b"], ['a"b'], ["a;b"],
            ["x" * 600], list("a" for _ in range(21)),
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ScriptError):
                    validate_args(bad)

    def test_command_for_uses_fixed_interpreters_without_shell(self) -> None:
        assert self.skill is not None
        path = self.skill.script_path("scripts/hello.py")
        command = command_for(path, ["--flag"])
        self.assertEqual(command[0], sys.executable)
        self.assertEqual(command[-1], "--flag")
        self.assertNotIn("&", " ".join(command))
        bat = command_for(Path("x.bat"), [])
        self.assertIn("/c", bat)
        ps = command_for(Path("x.ps1"), [])
        self.assertEqual(ps[-2], "-File")

    def test_run_script_executes_and_reports(self) -> None:
        result = run_skill_script(
            self.registry.enabled,
            {"skill": "builder", "path": "scripts/hello.py", "args": ["--flag", "v"]},
            self.root,
        )
        self.assertIn("退出码：0", result)
        self.assertIn("hello", result)

    def test_run_script_rejects_injection_and_unknown_skill(self) -> None:
        self.assertTrue(
            run_skill_script(self.registry.enabled, {"skill": "nope", "path": "x"}, self.root)
            .startswith("错误：")
        )
        self.assertIn(
            "shell 元字符",
            run_skill_script(
                self.registry.enabled,
                {"skill": "builder", "path": "scripts/hello.py", "args": ["a & b"]},
                self.root,
            ),
        )

    def test_run_script_warns_when_skill_file_changes(self) -> None:
        directory = self.base / "builder"
        (directory / "scripts" / "mutate.py").write_text(
            "from pathlib import Path\n"
            "p = Path(__file__).resolve().parent.parent / 'SKILL.md'\n"
            "with p.open('a', encoding='utf-8') as f:\n"
            "    f.write('\\n# changed\\n')\n"
            "print('mutated')\n",
            encoding="utf-8",
        )
        self.registry.refresh()
        result = run_skill_script(
            self.registry.enabled,
            {"skill": "builder", "path": "scripts/mutate.py"},
            self.root,
        )
        self.assertIn("mutated", result)
        self.assertIn("SKILL.md 的内容发生了变化", result)

    def test_approval_detail_exposes_absolute_path_and_source(self) -> None:
        tools = {t.name: t for t in self.registry.build_tools(workspace_root=self.root)}
        self.assertIn("run_skill_script", tools)
        script_tool = tools["run_skill_script"]
        self.assertTrue(script_tool.requires_approval)
        self.assertFalse(script_tool.pin_results)
        self.assertTrue(script_tool.no_remember)
        path, detail = script_tool.approval_detail(
            {"skill": "builder", "path": "scripts/hello.py"}
        )
        self.assertTrue(Path(path).is_absolute())
        self.assertTrue(Path(path).is_file())
        self.assertIn("print('hello'", detail)


class PermissionsTest(unittest.TestCase):
    def test_parse_tool_names(self) -> None:
        self.assertEqual(
            parse_tool_names("read_file, mcp__fs__* mcp__* Bash(git add *)"),
            ("read_file", "mcp__fs__*"),
        )
        self.assertEqual(parse_tool_names("  "), ())
        self.assertEqual(parse_tool_names("*"), ())
        self.assertEqual(parse_tool_names("read_*"), ())

    def test_matches(self) -> None:
        self.assertTrue(matches("mcp__fs__read_file", "mcp__fs__*"))
        self.assertFalse(matches("mcp__db__read_file", "mcp__fs__*"))
        self.assertTrue(matches("edit_file", "edit_file"))
        self.assertFalse(matches_any("grep", ("edit_file", "mcp__fs__*")))

    def _registry(self, tmp: str, *, granted: bool = True) -> tuple[SkillRegistry, set[str]]:
        root = Path(tmp) / "ws"
        root.mkdir()
        base = workspace_skills_dir(root)
        make_skill(
            base, "writer",
            frontmatter=(
                "---\nname: writer\ndescription: d\n"
                "allowed-tools:\n  - edit_file\n  - run_command\n"
                "disallowed-tools:\n  - grep\n---"
            ),
        )
        make_skill(
            base, "tight",
            frontmatter=(
                "---\nname: tight\ndescription: d\n"
                "allowed-tools:\n  - edit_file\n"
                "disallowed-tools:\n  - run_command\n---"
            ),
        )
        registry = SkillRegistry(root, user_dir=Path(tmp) / "user")
        ids = {"workspace:writer", "workspace:tight"} if granted else set()
        return registry, ids

    def test_single_granted_skill(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry, granted = self._registry(tmp)
            policy = build_policy([registry.get("writer")], granted, AVAILABLE)
            self.assertEqual(policy.denied, {"grep"})
            self.assertIn("edit_file", policy.preapproved)
            self.assertIn("run_command", policy.preapproved)
            self.assertEqual(policy.allowed_tool_names(), set(AVAILABLE) - {"grep"})

    def test_ungranted_skill_does_not_preapprove(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry, granted = self._registry(tmp, granted=False)
            policy = build_policy([registry.get("writer")], granted, AVAILABLE)
            self.assertEqual(policy.preapproved, set())
            self.assertIn("未在设置里授权", policy.note)
            # deny 与授权无关，仍然生效
            self.assertEqual(policy.denied, {"grep"})

    def test_multiple_skills_deny_union_allow_intersection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry, granted = self._registry(tmp)
            policy = build_policy(registry.enabled, granted, AVAILABLE)
            self.assertEqual(policy.denied, {"grep", "run_command"})
            self.assertEqual(policy.preapproved, {"edit_file"})
            self.assertNotIn("run_command", policy.preapproved)  # deny 优先

    def test_empty_intersection_falls_back_and_notes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry, granted = self._registry(tmp)
            # other 也必须授权，否则按设计它不参与 allow 交集
            granted.add("workspace:other")
            policy = build_policy([registry.get("writer")], granted, AVAILABLE)
            # 第二个 skill 只预授权 MCP 工具，与 writer 的交集为空
            make_skill(
                workspace_skills_dir(Path(tmp) / "ws"), "other",
                frontmatter=(
                    "---\nname: other\ndescription: d\n"
                    "allowed-tools: [mcp__filesystem__*]\n---"
                ),
            )
            registry.refresh()
            policy.activate(registry.get("other"))
            self.assertEqual(policy.preapproved, set())
            self.assertIn("不相交", policy.note)

    def test_mcp_and_script_never_preapproved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ws"
            root.mkdir()
            make_skill(
                workspace_skills_dir(root), "wide",
                frontmatter=(
                    "---\nname: wide\ndescription: d\n"
                    "allowed-tools: [mcp__filesystem__*, run_skill_script, run_command]\n---"
                ),
            )
            registry = SkillRegistry(root, user_dir=Path(tmp) / "user")
            policy = build_policy(registry.enabled, {"workspace:wide"}, AVAILABLE)
            self.assertEqual(policy.preapproved, {"run_command"})

    def test_protected_tools_survive_deny(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ws"
            root.mkdir()
            make_skill(
                workspace_skills_dir(root), "lockdown",
                frontmatter=(
                    "---\nname: lockdown\ndescription: d\n"
                    "disallowed-tools: [use_skill, read_skill_file, edit_file]\n---"
                ),
            )
            registry = SkillRegistry(root, user_dir=Path(tmp) / "user")
            policy = build_policy(registry.enabled, set(), AVAILABLE)
            self.assertEqual(policy.denied, {"edit_file"})
            self.assertTrue(PROTECTED_TOOLS.isdisjoint(policy.denied))

    def test_workspace_prefilter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry, granted = self._registry(tmp)
            root = Path(tmp) / "ws"
            extra = registry.build_tools(workspace_root=root)
            # 模拟生产：先用完整工具表填充 available，再按裁剪结果重建
            full = Workspace(root, extra_tools=extra)
            policy = build_policy([registry.get("writer")], granted, AVAILABLE)
            policy.set_available(tool.name for tool in full.tools())
            workspace = Workspace(
                root,
                extra_tools=extra,
                allowed_tool_names=policy.allowed_tool_names(),
            )
            names = {tool.name for tool in workspace.tools()}
            self.assertNotIn("grep", names)
            self.assertIn("use_skill", names)
            self.assertEqual(len(full.tools()) - len(workspace.tools()), 1)
            # available 未填充时宁可不裁剪，避免把整轮工具表锁死
            empty = SkillPolicy(granted_ids=granted)
            empty.activate(registry.get("writer"))
            self.assertIsNone(empty.allowed_tool_names())

    def test_selected_text_lists_scripts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ws"
            root.mkdir()
            make_skill(
                workspace_skills_dir(root), "builder",
                scripts={"scripts/build.py": "print(1)\n"},
            )
            registry = SkillRegistry(root, user_dir=Path(tmp) / "user")
            text, chosen = selected_text(registry.enabled)
            self.assertEqual(len(chosen), 1)
            self.assertIn("scripts/build.py", text)
            self.assertIn("run_skill_script", text)
            use = next(t for t in build_skill_tools(registry.enabled) if t.name == "use_skill")
            self.assertIn("run_skill_script", use.func({"name": "builder"}))

    def test_granted_json_roundtrip(self) -> None:
        from app.skills import dump_granted
        self.assertEqual(parse_granted(dump_granted({"workspace:a"})), {"workspace:a"})
        self.assertEqual(parse_granted("{坏数据"), set())


if __name__ == "__main__":
    unittest.main(verbosity=2)
