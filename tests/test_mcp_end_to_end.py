"""端到端：真实 stdio server → 工具适配 → Workspace → ReAct 循环。

不依赖真实模型，用按脚本返回的假模型驱动；验证「模型调用 MCP 工具」这条
完整链路，包括审批卡文案与结果回灌。
运行：.venv\\Scripts\\python.exe tests\\test_mcp_end_to_end.py
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from langchain_core.messages import AIMessage, ToolMessage

from app.agent import AgentRuntime, Workspace
from app.agent import events as E
from app.mcp import McpClientManager, McpServerConfig, available
from app.mcp.tools import build_mcp_tools
from test_agent_loop import AllowAll, ScriptedChatModel, tool_call

SERVER = Path(__file__).resolve().parent / "fixtures" / "echo_mcp_server.py"


@unittest.skipUnless(available(), "未安装 mcp 依赖")
class EndToEndTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.manager = McpClientManager()
        self.config = McpServerConfig.create(
            "echo", sys.executable, args=[str(SERVER)], timeout=60
        )
        statuses = self.manager.connect_all([self.config])
        self.assertTrue(statuses[0].connected, statuses[0].error)

    def tearDown(self) -> None:
        self.manager.close_all()
        self._tmp.cleanup()

    def test_model_calls_mcp_tool(self) -> None:
        tools = build_mcp_tools(self.manager)
        self.assertIn("mcp__echo__add", [tool.name for tool in tools])

        workspace = Workspace(self.root, extra_tools=tools)
        approval = AllowAll()
        model = ScriptedChatModel(
            responses=[
                tool_call("mcp__echo__add", {"a": 4, "b": 6}, "c1"),
                AIMessage(content="结果是 10"),
            ]
        )
        events: list = []
        runtime = AgentRuntime(model, workspace, approval)
        result = runtime.run("算一下 4+6", [], events.append)

        # 审批卡上能看出是哪个 server 的调用
        self.assertEqual(len(approval.requests), 1)
        self.assertEqual(approval.requests[0].tool, "mcp__echo__add")
        self.assertIn("MCP:echo", approval.requests[0].title)

        tool_messages = [m for m in result if isinstance(m, ToolMessage)]
        self.assertEqual(len(tool_messages), 1)
        self.assertIn("10", tool_messages[0].content)

        kinds = [event.kind for event in events]
        self.assertIn(E.TOOL_CALL, kinds)
        self.assertIn(E.TOOL_RESULT, kinds)
        self.assertEqual(kinds[-1], E.DONE)

    def test_plan_mode_exposes_no_mcp_tools(self) -> None:
        self.assertEqual(build_mcp_tools(self.manager, plan_mode=True), [])

    def test_tool_error_reaches_model_as_text(self) -> None:
        workspace = Workspace(self.root, extra_tools=build_mcp_tools(self.manager))
        model = ScriptedChatModel(
            responses=[
                tool_call("mcp__echo__fail", {}, "c1"),
                AIMessage(content="工具报错了"),
            ]
        )
        runtime = AgentRuntime(model, workspace, AllowAll())
        result = runtime.run("触发错误", [], lambda event: None)
        tool_messages = [m for m in result if isinstance(m, ToolMessage)]
        self.assertTrue(tool_messages[0].content.startswith("错误："))


if __name__ == "__main__":
    unittest.main(verbosity=2)
