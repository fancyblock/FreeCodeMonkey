"""MCP 工具适配：命名、schema、审批属性与结果前缀。

不需要真实 server：用一个假 manager 提供工具清单。
运行：.venv\\Scripts\\python.exe tests\\test_mcp_tools.py
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent.tools import DANGER_WRITE
from app.mcp import McpServerConfig, McpServerStatus, McpToolInfo
from app.mcp.tools import (
    MAX_TOOL_NAME,
    MCP_TOOL_PREFIX,
    build_mcp_tools,
    sanitize_segment,
    tool_name_for,
)


class FakeManager:
    """只实现 build_mcp_tools 用到的两个属性。"""

    def __init__(self, tools: list[McpToolInfo], statuses: list[McpServerStatus]) -> None:
        self._tools = tools
        self._statuses = statuses
        self.calls: list[tuple[str, str, dict]] = []
        self.result = ("ok", False)

    @property
    def tools(self) -> list[McpToolInfo]:
        return list(self._tools)

    @property
    def statuses(self) -> list[McpServerStatus]:
        return list(self._statuses)

    def call_tool(self, server_id: str, name: str, args: dict) -> tuple[str, bool]:
        self.calls.append((server_id, name, args))
        return self.result


def make_info(name: str, server: str = "demo", server_id: str = "s1") -> McpToolInfo:
    return McpToolInfo(
        server_id=server_id,
        server_name=server,
        name=name,
        description="做点什么",
        parameters={"type": "object", "properties": {"q": {"type": "string"}}},
    )


def make_status(server_id: str = "s1", auto_approve: bool = False) -> McpServerStatus:
    config = McpServerConfig.create("demo", "npx", auto_approve=auto_approve)
    config.id = server_id
    return McpServerStatus(config=config, connected=True)


class NamingTest(unittest.TestCase):
    def test_sanitize(self) -> None:
        self.assertEqual(sanitize_segment("my server/1"), "my_server_1")
        self.assertEqual(sanitize_segment("  "), "server")
        self.assertEqual(sanitize_segment("中文"), "__")

    def test_basic_name(self) -> None:
        name = tool_name_for(make_info("read_file"))
        self.assertEqual(name, "mcp__demo__read_file")
        self.assertTrue(name.startswith(MCP_TOOL_PREFIX))

    def test_long_name_is_clipped(self) -> None:
        info = make_info("a" * 80, server="s" * 80)
        name = tool_name_for(info)
        self.assertLessEqual(len(name), MAX_TOOL_NAME)
        self.assertTrue(name.startswith(MCP_TOOL_PREFIX))

    def test_conflict_gets_suffix(self) -> None:
        info = make_info("read_file")
        first = tool_name_for(info)
        second = tool_name_for(info, taken=[first])
        self.assertEqual(second, f"{first}_2")
        self.assertLessEqual(len(second), MAX_TOOL_NAME)

    def test_reserved_names_are_avoided(self) -> None:
        info = make_info("grep")
        name = tool_name_for(info, taken=["mcp__demo__grep"])
        self.assertNotEqual(name, "mcp__demo__grep")


class BuildToolsTest(unittest.TestCase):
    def test_plan_mode_returns_nothing(self) -> None:
        manager = FakeManager([make_info("read_file")], [make_status()])
        self.assertEqual(build_mcp_tools(manager, plan_mode=True), [])

    def test_tools_need_approval_by_default(self) -> None:
        manager = FakeManager([make_info("read_file")], [make_status()])
        tools = build_mcp_tools(manager)
        self.assertEqual(len(tools), 1)
        self.assertTrue(tools[0].requires_approval)
        self.assertEqual(tools[0].danger, DANGER_WRITE)

    def test_auto_approve_server(self) -> None:
        manager = FakeManager([make_info("read_file")], [make_status(auto_approve=True)])
        tools = build_mcp_tools(manager)
        self.assertFalse(tools[0].requires_approval)

    def test_description_marks_source(self) -> None:
        manager = FakeManager([make_info("read_file")], [make_status()])
        tools = build_mcp_tools(manager)
        self.assertIn("[MCP:demo]", tools[0].description)

    def test_schema_is_passed_through(self) -> None:
        manager = FakeManager([make_info("read_file")], [make_status()])
        tools = build_mcp_tools(manager)
        self.assertEqual(tools[0].parameters["properties"]["q"]["type"], "string")

    def test_runner_forwards_real_tool_name(self) -> None:
        manager = FakeManager([make_info("read_file")], [make_status()])
        tool = build_mcp_tools(manager)[0]
        result = tool.func({"q": "x"})
        self.assertEqual(result, "ok")
        self.assertEqual(manager.calls, [("s1", "read_file", {"q": "x"})])

    def test_error_result_gets_prefix(self) -> None:
        manager = FakeManager([make_info("read_file")], [make_status()])
        manager.result = ("server 炸了", True)
        tool = build_mcp_tools(manager)[0]
        self.assertTrue(tool.func({}).startswith("错误："))

    def test_existing_prefix_is_not_duplicated(self) -> None:
        manager = FakeManager([make_info("read_file")], [make_status()])
        manager.result = ("错误：已经带前缀", True)
        tool = build_mcp_tools(manager)[0]
        self.assertEqual(tool.func({}), "错误：已经带前缀")


if __name__ == "__main__":
    unittest.main(verbosity=2)
