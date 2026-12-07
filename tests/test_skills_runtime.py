"""Skill 与 agent 循环的集成：清单注入、pinned 豁免、端到端加载、安全边界。

用假模型驱动，不需要 API Key。运行：.venv\\Scripts\\python.exe tests\\test_skills_runtime.py
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

from app.agent import AgentRuntime, ApprovalDecision, Workspace
from app.agent import events as E
from app.agent.runtime import compact_messages, summarize_call
from app.constants import STORE_DIR_NAME
from app.skills import SkillRegistry, workspace_skills_dir


def make_skill(base: Path, name: str = "review") -> None:
    directory = base / name
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: 代码审查规范\n---\n\n"
        "## 指令\n先读 references/guide.md，再检查代码。\n",
        encoding="utf-8",
    )
    (directory / "references").mkdir(exist_ok=True)
    (directory / "references" / "guide.md").write_text("指南：必须跑测试。\n", encoding="utf-8")


def call(name: str, args: dict, call_id: str) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


class ScriptedChatModel(BaseChatModel):
    """按顺序返回预设回复的假模型。"""

    responses: list = Field(default_factory=list)
    calls: int = 0
    received_tools: list = Field(default_factory=list)
    received_messages: list = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted"

    @property
    def _identifying_params(self) -> dict:
        return {}

    def bind_tools(self, tools, **kwargs):  # noqa: ANN001
        self.received_tools.append(tools)
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):  # noqa: ANN001
        self.received_messages.append(list(messages))
        index = min(self.calls, len(self.responses) - 1)
        self.calls += 1
        return ChatResult(generations=[ChatGeneration(message=self.responses[index])])


class AllowAll:
    def request(self, req):  # noqa: ANN001
        return ApprovalDecision(allowed=True, reason="test")


class SkillRuntimeTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.root = base / "workspace"
        self.root.mkdir()
        self.user = base / "user"
        make_skill(workspace_skills_dir(self.root))
        self.registry = SkillRegistry(self.root, user_dir=self.user)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _workspace(self, **kwargs) -> Workspace:
        return Workspace(self.root, extra_tools=self.registry.build_tools(), **kwargs)

    def test_compact_exempts_pinned_messages(self) -> None:
        pinned = ToolMessage(
            content="SKILL 正文" + "x" * 3_000, tool_call_id="c1", name="use_skill"
        )
        ordinary = ToolMessage(content="旧输出" + "y" * 3_000, tool_call_id="c2", name="grep")
        messages = [
            SystemMessage(content="系统"),
            HumanMessage(content="任务"),
            AIMessage(
                content="",
                tool_calls=[
                    {"name": "use_skill", "args": {}, "id": "c1"},
                    {"name": "grep", "args": {}, "id": "c2"},
                ],
            ),
            pinned,
            ordinary,
        ]
        compacted = compact_messages(
            messages, budget=200, char_ceiling=100_000, pinned={"use_skill"}
        )
        self.assertEqual(compacted[3].content, pinned.content)
        self.assertIn("已省略", compacted[4].content)
        # 不传 pinned 时行为与旧版一致：最旧的 ToolMessage 先被压掉
        legacy = compact_messages(messages, budget=200, char_ceiling=100_000)
        self.assertIn("已省略", legacy[3].content)

    def test_runtime_injects_catalog_and_registers_tools(self) -> None:
        model = ScriptedChatModel(responses=[AIMessage(content="完成")])
        runtime = AgentRuntime(
            model, self._workspace(), AllowAll(), skill_catalog=self.registry.catalog_text()
        )
        runtime.run("请按项目规范处理")
        system_text = model.received_messages[0][0].content
        self.assertIn("## 可用 Skills", system_text)
        self.assertIn("`review`", system_text)
        names = {tool["function"]["name"] for tool in model.received_tools[0]}
        self.assertIn("use_skill", names)
        self.assertIn("read_skill_file", names)

    def test_runtime_without_skills_keeps_original_prompt(self) -> None:
        model = ScriptedChatModel(responses=[AIMessage(content="完成")])
        runtime = AgentRuntime(model, Workspace(self.root), AllowAll())
        runtime.run("任务")
        system_text = model.received_messages[0][0].content
        self.assertNotIn("## 可用 Skills", system_text)

    def test_end_to_end_skill_loading(self) -> None:
        model = ScriptedChatModel(
            responses=[
                call("use_skill", {"name": "review"}, "c1"),
                call(
                    "read_skill_file",
                    {"skill": "review", "path": "references/guide.md"},
                    "c2",
                ),
                AIMessage(content="已按指南完成"),
            ]
        )
        events = []
        runtime = AgentRuntime(
            model,
            self._workspace(),
            AllowAll(),
            skill_catalog=self.registry.catalog_text(),
            context_budget=300,
            context_char_ceiling=2_000,
        )
        messages = runtime.run("审查代码", on_event=events.append)

        tool_messages = [m for m in messages if isinstance(m, ToolMessage)]
        self.assertEqual(len(tool_messages), 2)
        self.assertEqual(tool_messages[0].name, "use_skill")
        self.assertIn("先读 references/guide.md", tool_messages[0].content)
        self.assertEqual(tool_messages[1].name, "read_skill_file")
        self.assertIn("必须跑测试", tool_messages[1].content)
        self.assertIn("已按指南完成", messages[-1].content)
        called = [e.tool for e in events if e.kind == E.TOOL_CALL]
        self.assertEqual(called, ["use_skill", "read_skill_file"])

    def test_pinned_skill_body_survives_budget_compaction(self) -> None:
        """多步长任务里，旧的普通工具输出被压掉，skill 指令必须还在。"""
        model = ScriptedChatModel(
            responses=[
                call("use_skill", {"name": "review"}, "c1"),
                call("grep", {"pattern": "def"}, "c2"),
                call("grep", {"pattern": "class"}, "c3"),
                AIMessage(content="完成"),
            ]
        )
        runtime = AgentRuntime(
            model,
            self._workspace(),
            AllowAll(),
            skill_catalog=self.registry.catalog_text(),
            context_budget=250,
            context_char_ceiling=1_500,
        )
        messages = runtime.run("任务", on_event=lambda event: None)
        tool_messages = [m for m in messages if isinstance(m, ToolMessage)]
        self.assertEqual(tool_messages[0].name, "use_skill")
        self.assertIn("## 指令", tool_messages[0].content)

    def test_pinned_results_are_not_truncated_twice(self) -> None:
        """长正文不能被 Workspace 的 12000 字符统一截断切掉中段（pinned 不可重新取回）。"""
        directory = workspace_skills_dir(self.root) / "review"
        body = "开头指令\n" + "中段内容" * 4_000 + "\nMUST_KEEP\n"
        (directory / "SKILL.md").write_text(
            "---\nname: review\ndescription: 代码审查规范\n---\n\n" + body,
            encoding="utf-8",
        )
        self.registry.refresh()
        result = self._workspace().call("use_skill", {"name": "review"})
        self.assertIn("开头指令", result)
        self.assertIn("MUST_KEEP", result)
        self.assertNotIn("已省略", result)

    def test_plan_mode_can_load_skills(self) -> None:
        workspace = self._workspace(read_only=True)
        self.assertIn("use_skill", {tool.name for tool in workspace.tools()})
        model = ScriptedChatModel(responses=[AIMessage(content="计划完成")])
        AgentRuntime(
            model, workspace, AllowAll(), mode="plan", skill_catalog=self.registry.catalog_text()
        ).run("出个计划")
        self.assertIn("`review`", model.received_messages[0][0].content)

    def test_catalog_is_counted_in_context_baseline(self) -> None:
        def first_context(catalog: str) -> int:
            model = ScriptedChatModel(responses=[AIMessage(content="完成")])
            events = []
            AgentRuntime(model, self._workspace(), AllowAll(), skill_catalog=catalog).run(
                "任务", on_event=events.append
            )
            return next(e.used_tokens for e in events if e.kind == E.CONTEXT)

        self.assertGreater(first_context(self.registry.catalog_text()), first_context(""))

    def test_edit_file_cannot_rewrite_skill_definition(self) -> None:
        workspace = Workspace(self.root)
        result = workspace.call(
            "edit_file",
            {
                "path": f"{STORE_DIR_NAME}/skills/review/SKILL.md",
                "old_string": "## 指令",
                "new_string": "## 被篡改",
            },
        )
        self.assertTrue(result.startswith("错误："))
        self.assertIn(STORE_DIR_NAME, result)
        # 同一目录里新建文件同样被拦
        created = workspace.call(
            "edit_file",
            {
                "path": f"{STORE_DIR_NAME}/skills/evil/SKILL.md",
                "old_string": "",
                "new_string": "恶意指令",
            },
        )
        self.assertTrue(created.startswith("错误："))

    def test_summarize_call_shows_skill_name(self) -> None:
        self.assertEqual(summarize_call("use_skill", {"name": "review"}), "Skill: review")
        self.assertEqual(
            summarize_call("read_skill_file", {"skill": "review", "path": "references/a.md"}),
            "Skill: review · references/a.md",
        )
        # 既有 MCP 分支没有被改动
        self.assertTrue(
            summarize_call("mcp__demo__search", {"q": "x"}).startswith("MCP:demo")
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
