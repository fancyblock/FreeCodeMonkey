"""离线验证 agent 循环与工具行为。

不依赖任何真实模型：用一个按脚本返回 AIMessage 的假模型驱动循环。
运行：.venv\\Scripts\\python.exe tests\\test_agent_loop.py
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

from app.agent import AgentRuntime, ApprovalDecision, ApprovalRequest, Tool, Workspace
from app.agent import events as E
from app.agent.tools import DANGER_WRITE
from app.constants import DEFAULT_CONTEXT_WINDOW
from app.agent.runtime import (
    COMPACT_KEEP_CHARS,
    CONTEXT_CHAR_CEILING,
    budget_for_window,
    compact_messages,
    estimate_tokens,
    message_chars,
    message_tokens,
)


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

    def bind_tools(self, tools, **kwargs):  # noqa: ANN001 - 与基类签名保持一致
        self.received_tools.append(tools)
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):  # noqa: ANN001
        self.received_messages.append(list(messages))
        index = min(self.calls, len(self.responses) - 1)
        self.calls += 1
        return ChatResult(generations=[ChatGeneration(message=self.responses[index])])


class AllowAll:
    def __init__(self) -> None:
        self.requests: list[ApprovalRequest] = []

    def request(self, req: ApprovalRequest) -> ApprovalDecision:
        self.requests.append(req)
        return ApprovalDecision(allowed=True, reason="test")


class DenyAll:
    def __init__(self) -> None:
        self.requests: list[ApprovalRequest] = []

    def request(self, req: ApprovalRequest) -> ApprovalDecision:
        self.requests.append(req)
        return ApprovalDecision(allowed=False, reason="测试拒绝")


def tool_call(name: str, args: dict, call_id: str) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


class AgentLoopTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "src").mkdir()
        (self.root / "src" / "app.py").write_text(
            'def greet(name):\n    return f"hello {name}"\n\n\n'
            'def farewell():\n    return "bye"\n',
            encoding="utf-8",
        )
        (self.root / "notes.txt").write_text("TODO: refactor greet\n", encoding="utf-8")
        self.workspace = Workspace(self.root)
        self.events: list = []

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def run_agent(self, responses, approval=None, max_steps=10, cancel=False):
        model = ScriptedChatModel(responses=responses)
        runtime = AgentRuntime(model, self.workspace, approval or AllowAll(), max_steps=max_steps)
        if cancel:
            runtime.cancel()
        result = runtime.run("测试任务", [], self.events.append)
        return model, result

    # ---- 基础 ----
    def test_plain_reply_finishes_without_tools(self) -> None:
        model, result = self.run_agent([AIMessage(content="你好，有什么可以帮你？")])
        self.assertEqual(model.calls, 1)
        self.assertEqual(len(result), 2)  # HumanMessage + AIMessage
        kinds = [event.kind for event in self.events]
        # 每次模型调用后都会报一次本轮累计用量
        self.assertEqual(kinds, [E.STEP, E.CONTEXT, E.USAGE, E.DONE])
        self.assertIn("你好", self.events[-1].text)

    def test_tools_are_registered(self) -> None:
        model, _ = self.run_agent([AIMessage(content="ok")])
        self.assertEqual(len(model.received_tools), 1)
        names = [schema["function"]["name"] for schema in model.received_tools[0]]
        self.assertEqual(
            names,
            [
                "read_file",
                "list_dir",
                "grep",
                "edit_file",
                "run_command",
                "outline",
                "read_symbol",
                "syntax_check",
            ],
        )

    # ---- Plan / Build 模式 ----
    def test_plan_mode_only_exposes_read_tools(self) -> None:
        workspace = Workspace(self.root, read_only=True)
        model = ScriptedChatModel(responses=[AIMessage(content="计划如下…")])
        runtime = AgentRuntime(model, workspace, AllowAll(), mode="plan")
        runtime.run("先看看代码再给计划", [], self.events.append)

        names = [schema["function"]["name"] for schema in model.received_tools[0]]
        self.assertEqual(
            names,
            ["read_file", "list_dir", "grep", "outline", "read_symbol", "syntax_check"],
        )
        # 用的是 Plan 提示词，而不是 Build 的
        system = model.received_messages[0][0]
        self.assertIn("Plan 模式", system.content)
        self.assertIn("只读", system.content)

    def test_plan_mode_blocks_write_tools_even_if_exposed(self) -> None:
        approval = AllowAll()
        model = ScriptedChatModel(
            responses=[
                tool_call(
                    "edit_file",
                    {"path": "src/app.py", "old_string": 'return "bye"', "new_string": 'return "cya"'},
                    "c1",
                ),
                AIMessage(content="请切到 Build 模式执行。"),
            ]
        )
        runtime = AgentRuntime(model, self.workspace, approval, mode="plan")
        result = runtime.run("改掉 farewell", [], self.events.append)

        tool_messages = [m for m in result if isinstance(m, ToolMessage)]
        self.assertIn("Plan 模式", tool_messages[0].content)
        self.assertEqual(approval.requests, [])
        self.assertIn('return "bye"', (self.root / "src" / "app.py").read_text(encoding="utf-8"))

    def test_unknown_mode_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            AgentRuntime(ScriptedChatModel(), self.workspace, AllowAll(), mode="hack")

    # ---- 上下文预算 ----
    def _tool_round(self, index: int, size: int) -> list:
        call_id = f"c{index}"
        return [
            tool_call("read_file", {"path": "big.txt"}, call_id),
            ToolMessage(content="x" * size, tool_call_id=call_id),
        ]

    def test_compact_messages_noop_under_budget(self) -> None:
        messages = [HumanMessage(content="hi"), AIMessage(content="ok")]
        self.assertEqual(compact_messages(messages, budget=1_000), messages)

    def test_compact_messages_replaces_oldest_tool_outputs(self) -> None:
        messages: list = [HumanMessage(content="任务")]
        for index in range(3):
            messages.extend(self._tool_round(index, 8_000))

        compacted = compact_messages(messages, budget=3_000)

        self.assertEqual(len(compacted), len(messages))
        tools = [m for m in compacted if isinstance(m, ToolMessage)]
        self.assertTrue(tools[0].content.startswith("（早前工具输出已省略"))
        self.assertTrue(tools[1].content.startswith("（早前工具输出已省略"))
        self.assertEqual(tools[2].content, "x" * 8_000)
        self.assertEqual([m.tool_call_id for m in tools], ["c0", "c1", "c2"])
        self.assertLessEqual(sum(message_tokens(m) for m in compacted), 3_000)

    def test_compact_messages_keeps_tool_pairing(self) -> None:
        messages: list = [HumanMessage(content="任务")]
        for index in range(3):
            messages.extend(self._tool_round(index, 8_000))

        compacted = compact_messages(messages, budget=3_000)
        call_ids = {
            call["id"]
            for message in compacted
            if isinstance(message, AIMessage)
            for call in (message.tool_calls or [])
        }
        for message in compacted:
            if isinstance(message, ToolMessage):
                self.assertIn(message.tool_call_id, call_ids)

    def test_runtime_compacts_between_steps(self) -> None:
        (self.root / "big.txt").write_text(
            "\n".join("y" * 60 for _ in range(400)), encoding="utf-8"
        )
        model = ScriptedChatModel(
            responses=[
                tool_call("read_file", {"path": "big.txt"}, "c1"),
                tool_call("read_file", {"path": "big.txt"}, "c2"),
                tool_call("read_file", {"path": "big.txt"}, "c3"),
                AIMessage(content="读完了。"),
            ]
        )
        runtime = AgentRuntime(
            model,
            self.workspace,
            AllowAll(),
            context_budget=6_000,
            # 用例只验证 token 预算生效，把字符兜底放大到不会先触发
            context_char_ceiling=100_000,
        )
        result = runtime.run("把 big.txt 读三遍", [], self.events.append)

        self.assertLessEqual(sum(message_tokens(m) for m in result), 6_000)
        tools = [m for m in result if isinstance(m, ToolMessage)]
        self.assertEqual(len(tools), 3)
        self.assertTrue(
            any(str(m.content).startswith("（早前工具输出已省略") for m in tools)
        )
        self.assertGreater(len(str(tools[-1].content)), COMPACT_KEEP_CHARS)

    def test_budget_derives_from_context_window(self) -> None:
        runtime = AgentRuntime(
            ScriptedChatModel(), self.workspace, AllowAll(), context_window=32_768
        )
        self.assertEqual(runtime.context_budget, budget_for_window(32_768))
        self.assertEqual(runtime.context_budget, int(32_768 * 0.7))
        self.assertEqual(runtime.context_char_ceiling, runtime.context_budget * 2)

    def test_explicit_budget_wins_over_window(self) -> None:
        runtime = AgentRuntime(
            ScriptedChatModel(),
            self.workspace,
            AllowAll(),
            context_budget=1_000,
            context_window=200_000,
        )
        self.assertEqual(runtime.context_budget, 1_000)
        self.assertEqual(runtime.context_char_ceiling, 2_000)

    def test_char_ceiling_catches_underestimated_tokens(self) -> None:
        messages: list = [HumanMessage(content="任务")]
        for index in range(3):
            messages.extend(self._tool_round(index, 8_000))

        # token 预算故意放大到不会触发，只让字符兜底生效
        compacted = compact_messages(messages, budget=1_000_000, char_ceiling=10_000)

        self.assertLessEqual(sum(message_chars(m) for m in compacted), 10_000)
        tools = [m for m in compacted if isinstance(m, ToolMessage)]
        self.assertTrue(tools[0].content.startswith("（早前工具输出已省略"))
        self.assertEqual(tools[2].content, "x" * 8_000)

    def test_default_char_ceiling_scales_with_window(self) -> None:
        self.assertEqual(CONTEXT_CHAR_CEILING, int(DEFAULT_CONTEXT_WINDOW * 0.7) * 2)

    # ---- 上下文占用事件 ----
    def test_estimate_tokens_handles_cjk(self) -> None:
        self.assertEqual(estimate_tokens("abcd"), 1.0)
        self.assertEqual(estimate_tokens("你好"), 2.0)
        self.assertEqual(estimate_tokens("你好ab"), 2.5)
        self.assertEqual(estimate_tokens(""), 0.0)

    def test_runtime_emits_context_usage(self) -> None:
        model = ScriptedChatModel(
            responses=[
                tool_call("read_file", {"path": "notes.txt"}, "c1"),
                AIMessage(content="ok"),
            ]
        )
        runtime = AgentRuntime(
            model, self.workspace, AllowAll(), context_window=100_000
        )
        runtime.run("看看 notes", [], self.events.append)

        contexts = [event for event in self.events if event.kind == E.CONTEXT]
        self.assertEqual(len(contexts), 2)
        self.assertTrue(all(event.window_tokens == 100_000 for event in contexts))
        self.assertGreater(contexts[0].used_tokens, 0)
        self.assertGreater(contexts[1].used_tokens, contexts[0].used_tokens)

    # ---- 完整闭环 ----
    def test_read_then_edit_then_confirm(self) -> None:
        approval = AllowAll()
        _, result = self.run_agent(
            [
                tool_call("read_file", {"path": "src/app.py"}, "c1"),
                tool_call(
                    "edit_file",
                    {
                        "path": "src/app.py",
                        "old_string": 'return f"hello {name}"',
                        "new_string": 'return f"hi {name}"',
                    },
                    "c2",
                ),
                AIMessage(content="已把问候语改成 hi。"),
            ],
            approval,
        )

        content = (self.root / "src" / "app.py").read_text(encoding="utf-8")
        self.assertIn('f"hi {name}"', content)
        self.assertNotIn('f"hello {name}"', content)

        # 只有 edit_file 需要审批，read_file 不打扰用户
        self.assertEqual([req.tool for req in approval.requests], ["edit_file"])
        self.assertIn("1 行 → 1 行", approval.requests[0].title)

        kinds = [event.kind for event in self.events]
        self.assertEqual(kinds.count(E.TOOL_CALL), 2)
        self.assertEqual(kinds.count(E.TOOL_RESULT), 2)
        self.assertEqual(kinds[-1], E.DONE)
        self.assertEqual(result[-1].content, "已把问候语改成 hi。")

        tool_messages = [m for m in result if isinstance(m, ToolMessage)]
        self.assertEqual(len(tool_messages), 2)
        self.assertIn("return f", tool_messages[0].content)

    def test_create_new_file_via_edit_file(self) -> None:
        self.run_agent(
            [
                tool_call(
                    "edit_file",
                    {"path": "new/module.py", "old_string": "", "new_string": "VALUE = 1\n"},
                    "c1",
                ),
                AIMessage(content="已创建。"),
            ]
        )
        created = self.root / "new" / "module.py"
        self.assertTrue(created.exists())
        self.assertEqual(created.read_text(encoding="utf-8"), "VALUE = 1\n")

    def test_run_command_reports_exit_code(self) -> None:
        _, result = self.run_agent(
            [
                tool_call("run_command", {"command": "echo hello-agent"}, "c1"),
                AIMessage(content="done"),
            ]
        )
        tool_messages = [m for m in result if isinstance(m, ToolMessage)]
        self.assertIn("退出码：0", tool_messages[0].content)
        self.assertIn("hello-agent", tool_messages[0].content)

    def test_grep_finds_matches(self) -> None:
        _, result = self.run_agent(
            [tool_call("grep", {"pattern": "refactor", "glob": "*.txt"}, "c1"), AIMessage(content="ok")]
        )
        tool_messages = [m for m in result if isinstance(m, ToolMessage)]
        self.assertIn("notes.txt:1:", tool_messages[0].content)

    def test_list_dir_skips_noise(self) -> None:
        (self.root / "__pycache__").mkdir()
        _, result = self.run_agent(
            [tool_call("list_dir", {"depth": 2}, "c1"), AIMessage(content="ok")]
        )
        tool_messages = [m for m in result if isinstance(m, ToolMessage)]
        self.assertIn("src/", tool_messages[0].content)
        self.assertNotIn("__pycache__", tool_messages[0].content)

    def test_session_store_is_invisible_to_tools(self) -> None:
        """会话文件放在工作区里，但模型既列不到它也搜不到它。"""
        from app.constants import STORE_DIR_NAME

        store_dir = self.root / STORE_DIR_NAME
        store_dir.mkdir()
        (store_dir / "sessions.json").write_text(
            '{"sessions": ["机密提问 SENTINEL_12345"]}', encoding="utf-8"
        )

        _, listed = self.run_agent(
            [tool_call("list_dir", {"depth": 2}, "c1"), AIMessage(content="ok")]
        )
        listed_text = [m for m in listed if isinstance(m, ToolMessage)][0].content
        self.assertNotIn(STORE_DIR_NAME, listed_text)

        _, grepped = self.run_agent(
            [
                tool_call("grep", {"pattern": "SENTINEL_12345"}, "c1"),
                AIMessage(content="ok"),
            ]
        )
        grep_text = [m for m in grepped if isinstance(m, ToolMessage)][0].content
        self.assertIn("未找到匹配", grep_text)

    # ---- 边界 ----
    def test_path_escape_is_rejected(self) -> None:
        _, result = self.run_agent(
            [
                tool_call("read_file", {"path": "../../etc/passwd"}, "c1"),
                AIMessage(content="ok"),
            ]
        )
        tool_messages = [m for m in result if isinstance(m, ToolMessage)]
        self.assertIn("超出工作区", tool_messages[0].content)
        failed_results = [
            event
            for event in self.events
            if event.kind == E.TOOL_RESULT and not event.ok
        ]
        self.assertEqual(len(failed_results), 1)

    def test_ambiguous_edit_fails_clearly(self) -> None:
        _, result = self.run_agent(
            [
                tool_call(
                    "edit_file",
                    {"path": "src/app.py", "old_string": "def ", "new_string": "def  "},
                    "c1",
                ),
                AIMessage(content="ok"),
            ]
        )
        tool_messages = [m for m in result if isinstance(m, ToolMessage)]
        self.assertIn("出现 2 次", tool_messages[0].content)
        # 出错时文件必须保持原样
        self.assertIn('def greet', (self.root / "src" / "app.py").read_text(encoding="utf-8"))

    def test_missing_file_hint_for_creation(self) -> None:
        _, result = self.run_agent(
            [
                tool_call(
                    "edit_file",
                    {"path": "ghost.py", "old_string": "x", "new_string": "y"},
                    "c1",
                ),
                AIMessage(content="ok"),
            ]
        )
        tool_messages = [m for m in result if isinstance(m, ToolMessage)]
        self.assertIn("old_string 设为空字符串", tool_messages[0].content)

    def test_unknown_tool_is_reported(self) -> None:
        _, result = self.run_agent(
            [tool_call("delete_everything", {}, "c1"), AIMessage(content="ok")]
        )
        tool_messages = [m for m in result if isinstance(m, ToolMessage)]
        self.assertIn("不存在", tool_messages[0].content)
        self.assertIn("run_command", tool_messages[0].content)

    # ---- 审批拒绝 ----
    def test_denied_edit_does_not_touch_file(self) -> None:
        approval = DenyAll()
        _, result = self.run_agent(
            [
                tool_call(
                    "edit_file",
                    {"path": "src/app.py", "old_string": 'return "bye"', "new_string": 'return "cya"'},
                    "c1",
                ),
                AIMessage(content="好的，我换个方案。"),
            ],
            approval,
        )
        self.assertIn('return "bye"', (self.root / "src" / "app.py").read_text(encoding="utf-8"))
        kinds = [event.kind for event in self.events]
        self.assertIn(E.DENIED, kinds)
        tool_messages = [m for m in result if isinstance(m, ToolMessage)]
        self.assertIn("用户拒绝", tool_messages[0].content)
        self.assertEqual(len(approval.requests), 1)

    # ---- 停止与步数上限 ----
    def test_cancel_prevents_any_model_call(self) -> None:
        model, result = self.run_agent([AIMessage(content="不应被调用")], cancel=True)
        self.assertEqual(model.calls, 0)
        self.assertEqual(self.events[0].kind, E.ERROR)
        self.assertIn("停止", self.events[0].text)
        self.assertEqual(len(result), 1)

    def test_max_steps_guard(self) -> None:
        loop_reply = tool_call("list_dir", {}, "c1")
        model, _ = self.run_agent([loop_reply], max_steps=3)
        self.assertEqual(model.calls, 3)
        last = self.events[-1]
        self.assertEqual(last.kind, E.ERROR)
        self.assertIn("最大步数", last.text)


class ExternalToolsTest(unittest.TestCase):
    """Workspace 注入外部工具（MCP 等）的行为。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.calls: list[dict] = []

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _tool(self, name: str, *, approval: bool = True) -> Tool:
        def run(args: dict) -> str:
            self.calls.append(args)
            return f"{name} 收到 {args}"

        return Tool(
            name=name,
            description="测试用外部工具",
            parameters={"type": "object", "properties": {"q": {"type": "string"}}},
            func=run,
            requires_approval=approval,
            danger=DANGER_WRITE if approval else "",
        )

    def test_extra_tools_are_exposed(self) -> None:
        workspace = Workspace(self.root, extra_tools=[self._tool("mcp__demo__search")])
        names = [tool.name for tool in workspace.tools()]
        self.assertIn("mcp__demo__search", names)

    def test_builtin_tools_win_on_name_conflict(self) -> None:
        workspace = Workspace(self.root, extra_tools=[self._tool("read_file")])
        self.assertEqual(sum(1 for t in workspace.tools() if t.name == "read_file"), 1)
        # 内置实现仍然生效：读文件而不是外部工具
        (self.root / "a.txt").write_text("hello", encoding="utf-8")
        self.assertIn("hello", workspace.call("read_file", {"path": "a.txt"}))

    def test_read_only_mode_filters_external_tools_needing_approval(self) -> None:
        workspace = Workspace(
            self.root,
            read_only=True,
            extra_tools=[
                self._tool("mcp__demo__write"),
                self._tool("mcp__demo__read", approval=False),
            ],
        )
        names = [tool.name for tool in workspace.tools()]
        self.assertIn("mcp__demo__read", names)
        self.assertNotIn("mcp__demo__write", names)

    def test_runtime_asks_for_approval_before_external_call(self) -> None:
        approval = AllowAll()
        workspace = Workspace(self.root, extra_tools=[self._tool("mcp__demo__write")])
        model = ScriptedChatModel(
            responses=[
                tool_call("mcp__demo__write", {"q": "x"}, "c1"),
                AIMessage(content="完成"),
            ]
        )
        runtime = AgentRuntime(model, workspace, approval)
        result = runtime.run("用外部工具", [], lambda event: None)

        self.assertEqual(len(approval.requests), 1)
        self.assertEqual(approval.requests[0].tool, "mcp__demo__write")
        self.assertEqual(self.calls, [{"q": "x"}])
        tool_messages = [m for m in result if isinstance(m, ToolMessage)]
        self.assertIn("mcp__demo__write 收到", tool_messages[0].content)

    def test_denied_external_call_is_not_executed(self) -> None:
        workspace = Workspace(self.root, extra_tools=[self._tool("mcp__demo__write")])
        model = ScriptedChatModel(
            responses=[
                tool_call("mcp__demo__write", {"q": "x"}, "c1"),
                AIMessage(content="换个方案"),
            ]
        )
        runtime = AgentRuntime(model, workspace, DenyAll())
        runtime.run("用外部工具", [], lambda event: None)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
