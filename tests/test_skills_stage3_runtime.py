"""三期与 agent 循环的集成：预授权、运行时拦截、Plan 只读、脚本审批。

用假模型驱动，不需要 API Key。运行：
.venv\\Scripts\\python.exe tests\\test_skills_stage3_runtime.py
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

from app.agent import AgentRuntime, ApprovalDecision, Workspace
from app.agent import events as E
from app.agent.runtime import summarize_call
from app.agent.tools import Tool
from app.skills import SkillPolicy, SkillRegistry, workspace_skills_dir
from app.skills.catalog import selected_text

WRITE_ARGS = {"path": "notes.txt", "old_string": "", "new_string": "hello"}


def make_skill(
    base: Path,
    name: str,
    *,
    frontmatter: str | None = None,
    body: str = "## 指令\n按规范执行。",
    script: str | None = None,
) -> Path:
    directory = base / name
    directory.mkdir(parents=True, exist_ok=True)
    header = frontmatter or f"---\nname: {name}\ndescription: {name} 的说明\n---"
    (directory / "SKILL.md").write_text(f"{header}\n\n{body}\n", encoding="utf-8")
    if script is not None:
        (directory / "scripts").mkdir(exist_ok=True)
        (directory / "scripts" / "build.py").write_text(script, encoding="utf-8")
    return directory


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


class RecordingApproval:
    """记录每次审批请求，可切换放行/拒绝。"""

    def __init__(self, allowed: bool = True) -> None:
        self.allowed = allowed
        self.requests: list = []

    def request(self, req):  # noqa: ANN001
        self.requests.append(req)
        return ApprovalDecision(allowed=self.allowed, reason="test channel")


class Stage3RuntimeTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.root = base / "workspace"
        self.root.mkdir()
        self.user = base / "user"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _registry(self, *, writer: bool = True, deny: bool = False, script: bool = False):
        base = workspace_skills_dir(self.root)
        if writer:
            tools = "allowed-tools: [edit_file, run_command]\n"
            if deny:
                tools += "disallowed-tools: [edit_file]\n"
            make_skill(
                base, "writer",
                frontmatter=f"---\nname: writer\ndescription: 写文件技能\n{tools}---",
                script="print('SCRIPT_RAN')\n" if script else None,
            )
        else:
            make_skill(base, "plain")
        return SkillRegistry(self.root, user_dir=self.user)

    def _assemble(
        self,
        registry: SkillRegistry,
        *,
        granted: set[str] | None = None,
        selected: list[str] | None = None,
        read_only: bool = False,
        extra: list[Tool] | None = None,
    ) -> tuple[Workspace, SkillPolicy, str, list]:
        """复刻 MainWindow 的提交链路：探测完整工具表 → 填充可用名 → 裁剪。"""
        policy = SkillPolicy(granted_ids=granted or set())
        bodies, active = selected_text(
            [registry.get(name) for name in (selected or []) if registry.get(name)]
        )
        skill_tools = registry.build_tools(
            preloaded={s.name for s in active},
            on_activate=policy.activate,
            workspace_root=self.root,
        )
        tools = [*skill_tools, *(extra or [])]
        probe = Workspace(self.root, read_only=read_only, extra_tools=tools)
        policy.set_available(tool.name for tool in probe.tools())
        policy.activate_many(active)
        workspace = Workspace(
            self.root,
            read_only=read_only,
            extra_tools=tools,
            allowed_tool_names=policy.allowed_tool_names(),
        )
        return workspace, policy, bodies, active

    @staticmethod
    def _tool_texts(messages: list) -> list[str]:
        """run() 返回 messages[1:]，第 0 条是任务、第 1 条是 AIMessage。"""
        return [m.content for m in messages if isinstance(m, ToolMessage)]

    def _runtime(
        self,
        workspace: Workspace,
        policy: SkillPolicy,
        bodies: str,
        responses: list,
        approval: RecordingApproval,
        *,
        mode: str = "build",
    ) -> tuple[ScriptedChatModel, list, list]:
        model = ScriptedChatModel(responses=responses)
        events: list = []
        runtime = AgentRuntime(
            model, workspace, approval, mode=mode,
            selected_skill_bodies=bodies, skill_policy=policy,
        )
        messages = runtime.run("执行任务", on_event=events.append)
        return model, messages, events

    # ---- 零回归 ----
    def test_no_permission_fields_keeps_legacy_behaviour(self) -> None:
        registry = self._registry(writer=False)
        workspace, policy, bodies, _ = self._assemble(registry)
        expected = RecordingApproval()
        model, messages, _ = self._runtime(
            workspace, policy, bodies,
            [call("edit_file", WRITE_ARGS, "c1"), AIMessage(content="完成")],
            expected,
        )
        self.assertEqual(len(expected.requests), 1)
        self.assertTrue((self.root / "notes.txt").exists())

        # 不带 policy 的旧版链路：system 文本与工具 schema 逐字一致
        legacy_ws = Workspace(self.root, extra_tools=registry.build_tools())
        legacy_model = ScriptedChatModel(responses=[AIMessage(content="完成")])
        AgentRuntime(legacy_model, legacy_ws, RecordingApproval()).run("执行任务")
        plain_model = ScriptedChatModel(responses=[AIMessage(content="完成")])
        AgentRuntime(
            plain_model, workspace, RecordingApproval(), skill_policy=policy
        ).run("执行任务")
        self.assertEqual(
            model.received_messages[0][0].content,
            legacy_model.received_messages[0][0].content,
        )
        self.assertEqual(
            plain_model.received_messages[0][0].content,
            legacy_model.received_messages[0][0].content,
        )
        self.assertEqual(plain_model.received_tools[0], legacy_model.received_tools[0])
        self.assertEqual(policy.denied, set())
        self.assertEqual(policy.preapproved, set())

    # ---- 预授权语义 ----
    def test_granted_selected_skill_skips_approval(self) -> None:
        registry = self._registry()
        workspace, policy, bodies, _ = self._assemble(
            registry, granted={"workspace:writer"}, selected=["writer"]
        )
        self.assertIn("edit_file", policy.preapproved)
        # 故意用拒绝通道：若真的走了审批，写文件一定失败
        deny = RecordingApproval(allowed=False)
        _, messages, _ = self._runtime(
            workspace, policy, bodies,
            [call("edit_file", WRITE_ARGS, "c1"), AIMessage(content="完成")], deny,
        )
        self.assertEqual(deny.requests, [])
        self.assertNotIn("用户拒绝", "\n".join(self._tool_texts(messages)))
        self.assertTrue((self.root / "notes.txt").exists())
        self.assertIn(
            "## 本轮用户指定的 Skills", self._system_text(workspace, policy, bodies)
        )

    def _system_text(self, workspace, policy, bodies) -> str:  # noqa: ANN001
        model = ScriptedChatModel(responses=[AIMessage(content="完成")])
        AgentRuntime(
            model, workspace, RecordingApproval(),
            selected_skill_bodies=bodies, skill_policy=policy,
        ).run("任务")
        return model.received_messages[0][0].content

    def test_ungranted_skill_still_requires_approval(self) -> None:
        registry = self._registry()
        workspace, policy, bodies, _ = self._assemble(registry, selected=["writer"])
        self.assertEqual(policy.preapproved, set())
        approval = RecordingApproval(allowed=False)
        _, messages, events = self._runtime(
            workspace, policy, bodies,
            [call("edit_file", WRITE_ARGS, "c1"), AIMessage(content="完成")], approval,
        )
        self.assertEqual(len(approval.requests), 1)
        self.assertIn("用户拒绝", "\n".join(self._tool_texts(messages)))
        self.assertTrue(any(e.kind == E.DENIED for e in events))
        self.assertIn("未在设置里授权", policy.note)

    def test_preapproval_does_not_carry_to_next_round(self) -> None:
        registry = self._registry()
        ws1, p1, b1, _ = self._assemble(
            registry, granted={"workspace:writer"}, selected=["writer"]
        )
        first = RecordingApproval()
        self._runtime(ws1, p1, b1, [AIMessage(content="完成")], first)
        self.assertIn("edit_file", p1.preapproved)

        # 下一轮重新构造 policy（granted 已被用户关掉），历史沿用第一轮结果
        ws2, p2, b2, _ = self._assemble(registry, selected=["writer"])
        self.assertEqual(p2.preapproved, set())
        second = RecordingApproval()
        _, messages, _ = self._runtime(
            ws2, p2, b2,
            [call("edit_file", WRITE_ARGS, "c1"), AIMessage(content="完成")], second,
        )
        self.assertEqual(len(second.requests), 1)
        # system 段不进 history：run() 返回值里没有 skill 正文
        self.assertNotIn("## 本轮用户指定的 Skills",
                         "\n".join(str(m.content) for m in messages))

    # ---- 运行时拦截与 Plan ----
    def test_denied_tool_prefiltered_before_approval(self) -> None:
        """显式选择的 skill：提交时就从 schema 裁掉，模型看不到也弹不了审批卡。"""
        registry = self._registry(deny=True)
        workspace, policy, bodies, _ = self._assemble(
            registry, granted={"workspace:writer"}, selected=["writer"]
        )
        self.assertIn("edit_file", policy.denied)
        self.assertNotIn("edit_file", {t.name for t in workspace.tools()})
        self.assertIn("use_skill", {t.name for t in workspace.tools()})
        approval = RecordingApproval()
        _, messages, events = self._runtime(
            workspace, policy, bodies,
            [call("edit_file", WRITE_ARGS, "c1"), AIMessage(content="完成")], approval,
        )
        self.assertEqual(approval.requests, [])
        self.assertIn("工具 edit_file 不存在", "\n".join(self._tool_texts(messages)))
        results = [e for e in events if e.kind == E.TOOL_RESULT]
        self.assertFalse(results[0].ok)

    def test_use_skill_activates_policy_mid_run(self) -> None:
        """模型按需加载的 skill：schema 已绑定，只能靠 on_activate 实时收紧。"""
        registry = self._registry(deny=True)
        workspace, policy, bodies, _ = self._assemble(registry, granted={"workspace:writer"})
        names = {t["function"]["name"] for t in
                 self._bound_tools(workspace, policy, bodies)}
        self.assertIn("use_skill", names)
        approval = RecordingApproval()
        _, messages, _ = self._runtime(
            workspace, policy, bodies,
            [
                call("use_skill", {"name": "writer"}, "c1"),
                call("edit_file", WRITE_ARGS, "c2"),
                AIMessage(content="完成"),
            ], approval,
        )
        self.assertIn("writer", policy.active_names)
        self.assertIn("禁止使用工具 edit_file", self._tool_texts(messages)[-1])
        # use_skill 只读免审批；edit_file 被拦，所以整个回合零审批请求
        self.assertEqual(approval.requests, [])
        self.assertFalse((self.root / "notes.txt").exists())

    def _bound_tools(self, workspace, policy, bodies):  # noqa: ANN001
        model = ScriptedChatModel(responses=[AIMessage(content="完成")])
        AgentRuntime(
            model, workspace, RecordingApproval(),
            selected_skill_bodies=bodies, skill_policy=policy,
        ).run("任务")
        return model.received_tools[0]

    def test_plan_mode_cannot_gain_write_permission(self) -> None:
        registry = self._registry()
        workspace, policy, bodies, _ = self._assemble(
            registry, granted={"workspace:writer"}, selected=["writer"], read_only=True
        )
        # 故意让策略里确实存在写工具的预授权，验证它也不能在 Plan 下凭空造出能力
        policy.set_available([*(t.name for t in workspace.tools()), "edit_file", "run_command"])
        self.assertIn("edit_file", policy.preapproved)
        self.assertNotIn("edit_file", {t.name for t in workspace.tools()})
        approval = RecordingApproval()
        _, messages, _ = self._runtime(
            workspace, policy, bodies,
            [call("edit_file", WRITE_ARGS, "c1"), AIMessage(content="计划完成")],
            approval, mode="plan",
        )
        # Plan 分支优先于 policy：写工具在 schema 里就不存在
        self.assertEqual(approval.requests, [])
        self.assertIn("工具 edit_file 不存在", "\n".join(self._tool_texts(messages)))

    # ---- 脚本执行与审批 ----
    def test_script_approval_exposes_source_and_disables_remember(self) -> None:
        registry = self._registry(script=True)
        workspace, policy, bodies, _ = self._assemble(registry)
        approval = RecordingApproval()
        args = {"skill": "writer", "path": "scripts/build.py", "args": ["--flag"]}
        _, messages, _ = self._runtime(
            workspace, policy, bodies,
            [call("run_skill_script", args, "c1"), AIMessage(content="完成")], approval,
        )
        self.assertEqual(len(approval.requests), 1)
        req = approval.requests[0]
        self.assertFalse(req.allow_remember)
        self.assertTrue(Path(req.source_path).is_absolute())
        self.assertTrue(Path(req.source_path).as_posix().endswith("scripts/build.py"))
        self.assertIn("脚本源码", req.detail)
        tool_text = "\n".join(self._tool_texts(messages))
        self.assertIn("SCRIPT_RAN", tool_text)
        self.assertIn("退出码：0", tool_text)

    def test_script_denied_does_not_execute(self) -> None:
        registry = self._registry(script=True)
        workspace, policy, bodies, _ = self._assemble(registry)
        approval = RecordingApproval(allowed=False)
        _, messages, _ = self._runtime(
            workspace, policy, bodies,
            [
                call("run_skill_script", {"skill": "writer", "path": "scripts/build.py"}, "c1"),
                AIMessage(content="完成"),
            ], approval,
        )
        tool_text = "\n".join(self._tool_texts(messages))
        self.assertIn("用户拒绝", tool_text)
        self.assertNotIn("SCRIPT_RAN", tool_text)

    def test_script_tool_hidden_in_plan(self) -> None:
        registry = self._registry(script=True)
        workspace, _, _, _ = self._assemble(registry, read_only=True)
        self.assertNotIn("run_skill_script", {t.name for t in workspace.tools()})

    def test_mcp_tool_never_preapproved(self) -> None:
        registry = self._registry()
        external = Tool(
            name="mcp__demo__write",
            description="外部写工具",
            parameters={"type": "object", "properties": {}},
            func=lambda args: "外部执行完成",
            requires_approval=True,
            danger="write",
        )
        workspace, policy, bodies, _ = self._assemble(
            registry, granted={"workspace:writer"}, extra=[external]
        )
        approval = RecordingApproval()
        self._runtime(
            workspace, policy, bodies,
            [call("mcp__demo__write", {}, "c1"), AIMessage(content="完成")], approval,
        )
        self.assertEqual(len(approval.requests), 1)

    def test_summarize_call_script_branch(self) -> None:
        text = summarize_call(
            "run_skill_script", {"skill": "writer", "path": "scripts/build.py", "args": ["a"]}
        )
        self.assertIn("Skill: writer", text)
        self.assertIn("scripts/build.py", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
