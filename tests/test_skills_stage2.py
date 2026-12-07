"""二期核心：显式加载的 system 段落、清单排除、工具去重、历史隔离与匹配规则。

运行：.venv\\Scripts\\python.exe tests\\test_skills_stage2.py
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langchain_core.messages import AIMessage, SystemMessage

from app.agent import AgentRuntime, Workspace
from app.agent.prompts import BUILD_PROMPT
from app.skills import (
    MAX_SELECTED_SKILLS,
    SkillRegistry,
    catalog_text,
    match_skills,
    selected_text,
    workspace_skills_dir,
)
from app.skills.catalog import HEADER, SELECTED_HEADER
from app.skills.tools import build_skill_tools
from test_skills_runtime import AllowAll, ScriptedChatModel


def make_skill(
    base: Path,
    name: str,
    *,
    description: str = "代码审查规范",
    triggers: str = "",
    body: str = "## 指令\n按规范执行。",
) -> None:
    directory = base / name
    directory.mkdir(parents=True, exist_ok=True)
    meta = f"---\nname: {name}\ndescription: {description}\n"
    if triggers:
        meta += f"triggers: {triggers}\n"
    (directory / "SKILL.md").write_text(meta + f"---\n\n{body}\n", encoding="utf-8")


class Stage2CoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.root = base / "workspace"
        self.root.mkdir()
        self.user = base / "user"
        self.base = workspace_skills_dir(self.root)
        make_skill(
            self.base, "review", triggers="[代码审查, review]",
            body="## 指令\n先跑测试再给结论。",
        )
        make_skill(
            self.base, "deploy", description="发布流程说明",
            triggers="[发布, deploy]", body="## 指令\n发布前先打标签。",
        )
        make_skill(self.base, "style", description="编码风格约定", body="## 指令\n用四个空格。")
        self.registry = SkillRegistry(self.root, user_dir=self.user)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # ---- 段落生成 ----
    def test_selected_text_empty_when_no_skill(self) -> None:
        self.assertEqual(selected_text([]), ("", []))

    def test_selected_text_contains_header_and_body(self) -> None:
        text, chosen = self.registry.selected_text(["review"])
        self.assertEqual([s.name for s in chosen], ["review"])
        self.assertIn(SELECTED_HEADER, text)
        self.assertIn("先跑测试再给结论", text)
        self.assertIn("Skill: review", text)

    def test_registry_drops_unknown_or_disabled_names(self) -> None:
        self.registry.refresh(disabled={"workspace:review"})
        text, chosen = self.registry.selected_text(["review", "missing", "deploy"])
        self.assertEqual([s.name for s in chosen], ["deploy"])
        self.assertIn("发布前先打标签", text)
        self.assertNotIn("先跑测试", text)

    def test_catalog_excludes_preloaded(self) -> None:
        skills = self.registry.enabled
        text = catalog_text(skills, exclude={"review"})
        self.assertIn(HEADER, text)
        self.assertNotIn("`review`", text)
        self.assertIn("`deploy`", text)
        self.assertEqual(catalog_text(skills, exclude={"review", "deploy", "style"}), "")

    def test_selected_text_caps_count(self) -> None:
        make_skill(self.base, "extra", description="额外技能")
        self.registry.refresh()
        _, chosen = self.registry.selected_text(["review", "deploy", "style", "extra"])
        self.assertEqual(len(chosen), MAX_SELECTED_SKILLS)

    def test_selected_text_caps_total_chars(self) -> None:
        make_skill(self.base, "long-a", body="A" * 19_000)
        make_skill(self.base, "long-b", body="B" * 19_000)
        self.registry.refresh()
        _, chosen = self.registry.selected_text(["long-a", "long-b"])
        self.assertEqual([s.name for s in chosen], ["long-a"])

    # ---- 工具去重与配额 ----
    def test_preloaded_skill_is_not_reloaded_and_does_not_use_quota(self) -> None:
        make_skill(self.base, "e", description="第五个技能")
        self.registry.refresh()
        tools = build_skill_tools(self.registry.enabled, preloaded={"review"})
        use = next(t for t in tools if t.name == "use_skill")
        self.assertIn("已在本轮系统提示词", use.func({"name": "review"}))
        # review 不占配额：剩下三个仍可全部加载，第四个才被拒
        for name in ("deploy", "style", "e"):
            self.assertNotIn("本轮最多加载", use.func({"name": name}))
        make_skill(self.base, "f", description="第六个技能")
        self.registry.refresh()
        tools = build_skill_tools(self.registry.enabled, preloaded={"review"})
        use = next(t for t in tools if t.name == "use_skill")
        for name in ("deploy", "style", "e"):
            use.func({"name": name})
        self.assertIn("本轮最多加载", use.func({"name": "f"}))

    def test_read_skill_file_still_available_for_preloaded(self) -> None:
        (self.base / "review" / "guide.md").write_text("指南内容", encoding="utf-8")
        tools = build_skill_tools(self.registry.enabled, preloaded={"review"})
        reader = next(t for t in tools if t.name == "read_skill_file")
        self.assertIn("指南内容", reader.func({"skill": "review", "path": "guide.md"}))

    # ---- runtime 注入 ----
    def test_runtime_injects_selected_bodies_into_system_prompt(self) -> None:
        bodies, active = self.registry.selected_text(["review"])
        model = ScriptedChatModel(responses=[AIMessage(content="完成")])
        runtime = AgentRuntime(
            model,
            Workspace(self.root),
            AllowAll(),
            skill_catalog=self.registry.catalog_text(exclude={s.name for s in active}),
            selected_skill_bodies=bodies,
        )
        runtime.run("帮我改代码", [])
        system = model.received_messages[0][0]
        self.assertIsInstance(system, SystemMessage)
        self.assertIn("先跑测试再给结论", system.content)
        self.assertLess(
            system.content.index("## 可用 Skills"),
            system.content.index(SELECTED_HEADER),
        )

    def test_selected_bodies_never_enter_history(self) -> None:
        bodies, active = self.registry.selected_text(["review"])
        model = ScriptedChatModel(responses=[AIMessage(content="完成")])
        runtime = AgentRuntime(
            model,
            Workspace(self.root),
            AllowAll(),
            skill_catalog=self.registry.catalog_text(exclude={s.name for s in active}),
            selected_skill_bodies=bodies,
        )
        first = runtime.run("第一轮", [])
        for message in first:
            self.assertNotIn("先跑测试再给结论", str(message.content))
        # 第二轮即使不再注入，历史里也不该残留上一轮的正文
        model2 = ScriptedChatModel(responses=[AIMessage(content="完成")])
        runtime2 = AgentRuntime(model2, Workspace(self.root), AllowAll())
        runtime2.run("第二轮", first)
        self.assertNotIn("先跑测试再给结论", model2.received_messages[0][0].content)
        for message in model2.received_messages[0][1:]:
            self.assertNotIn("先跑测试再给结论", str(message.content))

    def test_no_selection_keeps_phase1_prompt_unchanged(self) -> None:
        model = ScriptedChatModel(responses=[AIMessage(content="完成")])
        runtime = AgentRuntime(model, Workspace(self.root), AllowAll())
        runtime.run("任务", [])
        content = model.received_messages[0][0].content
        self.assertTrue(content.startswith(BUILD_PROMPT[:20]))
        self.assertNotIn(SELECTED_HEADER, content)
        self.assertNotIn(HEADER, content)

    # ---- frontmatter triggers 与匹配 ----
    def test_triggers_are_parsed_and_capped(self) -> None:
        review = self.registry.get("review")
        assert review is not None
        self.assertIn("代码审查", review.triggers)
        self.assertEqual(self.registry.get("style").triggers, "")  # type: ignore[union-attr]

    def test_match_prefers_explicit_triggers(self) -> None:
        self.assertEqual(match_skills("请帮我做一次代码审查", self.registry.enabled), ["review"])
        self.assertEqual(match_skills("准备发布", self.registry.enabled), ["deploy"])

    def test_match_falls_back_to_description(self) -> None:
        # style 没有 triggers，靠描述「编码风格约定」的前四字兜底
        self.assertIn("style", match_skills("按编码风格整理一下", self.registry.enabled))

    def test_match_limits_two_and_ignores_empty_task(self) -> None:
        make_skill(self.base, "a", description="通用", triggers="[任务]")
        make_skill(self.base, "b", description="通用", triggers="[任务]")
        make_skill(self.base, "c", description="通用", triggers="[任务]")
        self.registry.refresh()
        self.assertEqual(len(match_skills("任务", self.registry.enabled)), 2)
        self.assertEqual(match_skills("   ", self.registry.enabled), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
