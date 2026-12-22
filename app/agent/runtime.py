"""ReAct 循环：模型产出工具调用 → 执行 → 结果回灌 → 继续推理。

刻意实现为线性循环：只有一个 agent，没有分支，也没有跨进程恢复的需求。
LangGraph 的 interrupt / checkpointer 主要买的是「持久化中断 + 图编排」，
这里用不上，反而会让中断语义穿透 QThread 变得更难调试。

将来若要做多 agent 或断点续跑，只需把 run() 换成图执行，
事件序列（events.py）与审批协议（approval.py）不需要改动。
"""

from __future__ import annotations

import json
import platform
from typing import Any, Callable

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)

from app.constants import DEFAULT_CONTEXT_WINDOW
from app.i18n import tr
from app.skills.permissions import SkillPolicy

from . import events as E
from .approval import ApprovalChannel, ApprovalDecision, ApprovalRequest
from .changes import FileChange
from .events import AgentEvent
from .prompts import PROMPTS
from .tools import Workspace
from .usage import TokenUsage, message_usage

MAX_STEPS = 300
HISTORY_LIMIT = 40
EVENT_PREVIEW_CHARS = 500
# 上下文预算按 token 计，与界面进度条同一标尺。留成窗口的比例而不是固定值，
# 窗口小的模型（本地 32k）不会被压得太狠，窗口大的模型（200k）也不会白白浪费。
CONTEXT_BUDGET_RATIO = 0.7
CONTEXT_TOKEN_BUDGET = int(DEFAULT_CONTEXT_WINDOW * CONTEXT_BUDGET_RATIO)
# 兜底硬上限（字符）：estimate_tokens 会低估 base64、压缩过的 JS、非 CJK 的非拉丁文字，
# 所以再按「预算 token × 最坏字符/token 比」压一道。正常内容永远碰不到它。
CONTEXT_CHARS_PER_TOKEN_WORST = 2
CONTEXT_CHAR_CEILING = CONTEXT_TOKEN_BUDGET * CONTEXT_CHARS_PER_TOKEN_WORST
# 字符只用于兜底裁剪的保留量，不参与预算判定。
COMPACT_KEEP_CHARS = 4_000
COMPACT_PLACEHOLDER = tr("agent.runtime.1")


def content_text(content: Any) -> str:
    """把消息内容（字符串或多模态块列表）压平成纯文本。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict):
                parts.append(str(block.get("text", "")))
            else:
                parts.append(str(block))
        return "".join(parts)
    if content is None:
        return ""
    return str(content)


def clip_text(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def trim_history(messages: list[BaseMessage], limit: int = HISTORY_LIMIT) -> list[BaseMessage]:
    """截断历史，且不留下没有对应 AIMessage 的孤儿 ToolMessage。"""
    if len(messages) <= limit:
        return list(messages)
    trimmed = list(messages[-limit:])
    while trimmed and not isinstance(trimmed[0], (HumanMessage, AIMessage)):
        trimmed.pop(0)
    return trimmed


def message_chars(message: BaseMessage) -> int:
    """一条消息的字符数，只服务于字符兜底上限，不参与预算判定。"""
    size = len(content_text(message.content))
    for call in getattr(message, "tool_calls", None) or []:
        args = call.get("args") if isinstance(call, dict) else None
        if args is None:
            continue
        try:
            size += len(json.dumps(args, ensure_ascii=False))
        except (TypeError, ValueError):
            size += len(str(args))
    return size


def estimate_tokens(text: str) -> float:
    """粗略估算 token 数：CJK 字符约 1 token/字，其余约 4 字符/token。"""
    cjk = 0
    for char in text:
        code = ord(char)
        if (
            0x4E00 <= code <= 0x9FFF      # CJK 统一表意文字
            or 0x3000 <= code <= 0x303F   # CJK 标点
            or 0xFF00 <= code <= 0xFFEF   # 全角字符
        ):
            cjk += 1
    return cjk + (len(text) - cjk) / 4


def message_tokens(message: BaseMessage) -> float:
    """估算一条消息的 token 数：正文 + AIMessage 的工具参数。"""
    total = estimate_tokens(content_text(message.content))
    for call in getattr(message, "tool_calls", None) or []:
        args = call.get("args") if isinstance(call, dict) else None
        if args is None:
            continue
        try:
            raw = json.dumps(args, ensure_ascii=False)
        except (TypeError, ValueError):
            raw = str(args)
        total += estimate_tokens(raw)
    return total


def budget_for_window(window_tokens: int, ratio: float = CONTEXT_BUDGET_RATIO) -> int:
    """由模型上下文窗口推导单次请求的 token 预算。"""
    window = window_tokens if window_tokens > 0 else DEFAULT_CONTEXT_WINDOW
    return max(int(window * ratio), 1)


def _placeholder(size: int) -> str:
    return tr("agent.runtime._placeholder.1", COMPACT_PLACEHOLDER, size)


def _clip_middle(text: str, limit: int = COMPACT_KEEP_CHARS) -> str:
    """保留头尾、省略中间，用于兜底裁剪仍然过大的工具结果。"""
    if len(text) <= limit:
        return text
    head = limit * 2 // 5
    tail = limit - head
    removed = len(text) - limit
    return tr("agent.runtime._clip_middle.1", text[:head], removed, text[-tail:])


def compact_messages(
    messages: list[BaseMessage],
    budget: float = CONTEXT_TOKEN_BUDGET,
    char_ceiling: int = CONTEXT_CHAR_CEILING,
    pinned: set[str] | None = None,
) -> list[BaseMessage]:
    """把消息正文压到预算内：只替换工具输出，不删除任何消息。

    预算与界面进度条用同一个估算函数（estimate_tokens）度量，避免两套标尺
    互相打架。字符上限是兜底：token 估算对 base64、压缩过的 JS 会低估，
    此时靠它拦住。保留全部消息与顺序，因此 tool_calls / ToolMessage 的配对
    始终合法。第一遍从最旧的工具结果开始替换成占位行；仍超限时再对较新的
    工具结果做头尾裁剪。被省略的输出可以靠模型重新调用工具取回。

    ``pinned`` 里的工具名（按 ToolMessage.name 匹配）不参与压缩：skill 正文
    是跨多步生效的指令，压成占位符会让模型执行到一半失去规范。代价是这部分
    内容固定占预算，因此工具侧必须限制正文长度与单轮激活数。
    """
    if budget <= 0 and char_ceiling <= 0:
        return messages
    pinned_names = set(pinned or ())
    # 任一上限 <= 0 视为该维度不设限；两者都有值时各自独立生效
    token_limit = budget if budget > 0 else float("inf")
    ceiling = char_ceiling if char_ceiling > 0 else float("inf")
    total = sum(message_tokens(message) for message in messages)
    chars = sum(message_chars(message) for message in messages)
    if total <= token_limit and chars <= ceiling:
        return messages

    compacted = list(messages)
    for index, message in enumerate(compacted):
        if total <= token_limit and chars <= ceiling:
            break
        if not isinstance(message, ToolMessage):
            continue
        if getattr(message, "name", None) in pinned_names:
            continue
        text = content_text(message.content)
        if text.startswith(COMPACT_PLACEHOLDER):
            continue
        placeholder = _placeholder(len(text))
        saving_tokens = estimate_tokens(text) - estimate_tokens(placeholder)
        saving_chars = len(text) - len(placeholder)
        if saving_tokens <= 0 and saving_chars <= 0:
            continue
        compacted[index] = ToolMessage(
            content=placeholder,
            tool_call_id=message.tool_call_id,
            name=getattr(message, "name", None),
        )
        total -= saving_tokens
        chars -= saving_chars

    for index, message in enumerate(compacted):
        if total <= token_limit and chars <= ceiling:
            break
        if not isinstance(message, ToolMessage):
            continue
        if getattr(message, "name", None) in pinned_names:
            continue
        text = content_text(message.content)
        if text.startswith(COMPACT_PLACEHOLDER):
            continue
        clipped = _clip_middle(text)
        saving_tokens = estimate_tokens(text) - estimate_tokens(clipped)
        saving_chars = len(text) - len(clipped)
        if saving_tokens <= 0 and saving_chars <= 0:
            continue
        compacted[index] = ToolMessage(
            content=clipped,
            tool_call_id=message.tool_call_id,
            name=getattr(message, "name", None),
        )
        total -= saving_tokens
        chars -= saving_chars

    return compacted


def _is_error(result: str) -> bool:
    return result.startswith((tr("agent.runtime._is_error.1"), tr("agent.runtime._is_error.2")))


def summarize_call(tool_name: str, args: dict[str, Any]) -> str:
    """一行描述一次工具调用，供审批弹窗与界面步骤共用。"""
    if tool_name == "run_command":
        return clip_text(str(args.get("command", "")), 90)
    if tool_name.startswith("mcp__"):
        # 形如 mcp__filesystem__read_file：中间一段是 server 名
        parts = tool_name.split("__")
        server = parts[1] if len(parts) > 1 else "mcp"
        detail = clip_text(json.dumps(args, ensure_ascii=False), 90)
        return f"MCP:{server} · {detail}"
    if tool_name == "use_skill":
        return f"Skill: {args.get('name', '')}"
    if tool_name == "read_skill_file":
        return f"Skill: {args.get('skill', '')} · {args.get('path', '')}"
    if tool_name == "run_skill_script":
        params = args.get("args") or []
        detail = (
            f" · {clip_text(json.dumps(params, ensure_ascii=False), 60)}" if params else ""
        )
        return f"Skill: {args.get('skill', '')} · {args.get('path', '')}{detail}"
    if tool_name == "edit_file":
        path = str(args.get("path", ""))
        old = args.get("old_string")
        new = args.get("new_string")
        if old == "":
            return tr("agent.runtime.summarize_call.1", path)
        old_lines = len(str(old).splitlines())
        new_lines = len(str(new).splitlines())
        return tr("agent.runtime.summarize_call.2", path, old_lines, new_lines)
    if tool_name == "outline":
        path = str(args.get("path") or ".")
        return f"{path} · depth={args.get('depth') or 1}"
    if tool_name == "read_symbol":
        return f"{args.get('path', '')} · {args.get('name', '')}"
    if tool_name == "syntax_check":
        return str(args.get("path") or ".")
    return clip_text(json.dumps(args, ensure_ascii=False), 90)


def _format_detail(args: dict[str, Any]) -> str:
    try:
        text = json.dumps(args, ensure_ascii=False, indent=2)
    except (TypeError, ValueError):
        text = str(args)
    return clip_text(text, 4000)


class AgentRuntime:
    """一次 agent 任务的执行器。实例不可跨任务复用。"""

    def __init__(
        self,
        model: BaseChatModel,
        workspace: Workspace,
        approval: ApprovalChannel,
        max_steps: int = MAX_STEPS,
        mode: str = "build",
        context_budget: int | None = None,
        context_window: int = DEFAULT_CONTEXT_WINDOW,
        context_char_ceiling: int | None = None,
        skill_catalog: str = "",
        selected_skill_bodies: str = "",
        skill_policy: SkillPolicy | None = None,
        project_rules: str = "",
    ) -> None:
        if mode not in PROMPTS:
            raise ValueError(tr("agent.runtime.AgentRuntime.__init__.1", mode, tr("punctuation.list_sep").join(PROMPTS)))
        self._model = model
        self._workspace = workspace
        self._approval = approval
        self._max_steps = max_steps
        self._mode = mode
        # skill 清单与显式选中的正文都是 system prompt 的追加段落；两者为空时
        # 提示词与旧版逐字一致。system 段不参与压缩，也不进 run() 返回的历史。
        self._skill_catalog = skill_catalog.strip()
        self._selected_skill_bodies = selected_skill_bodies.strip()
        # 规则（项目级 + 用户级全局，启用项）由 RuleRegistry 拼好传入：
        # 常驻 system prompt，不占工具表、不进会话历史。为空时提示词逐字不变。
        self._project_rules = project_rules.strip()
        # 可变对象：use_skill 按需加载时会原地激活新 skill，后续步骤即时生效。
        # None 表示本轮没有任何 skill 权限约束，行为与一/二期完全一致。
        self._skill_policy = skill_policy
        self._context_window = context_window if context_window > 0 else DEFAULT_CONTEXT_WINDOW
        # 预算默认随窗口推导，显式传入时才覆盖（测试与将来的设置项用得上）
        self._context_budget = (
            int(context_budget)
            if context_budget is not None and context_budget > 0
            else budget_for_window(self._context_window)
        )
        # 字符兜底跟随生效预算走，显式覆盖预算时上限也一起缩放
        self._context_char_ceiling = (
            int(context_char_ceiling)
            if context_char_ceiling is not None and context_char_ceiling > 0
            else self._context_budget * CONTEXT_CHARS_PER_TOKEN_WORST
        )
        self._cancelled = False
        # 本轮改动了哪些文件：开始执行第一个写/命令工具前拍快照，run() 结束时结算
        self._baseline: dict[str, tuple[int, int]] | None = None
        self._changes: list[FileChange] = []
        # 本轮累计的模型用量：每次调用返回后累加，界面用它更新 token 标签
        self._usage = TokenUsage()

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def changes(self) -> list[FileChange]:
        """本轮工作区里被改动过的文件；任务结束后由界面列出来。"""
        return list(self._changes)

    @property
    def usage(self) -> TokenUsage:
        """本轮模型的 token 用量（输入 / 输出各是各次调用的累加）。"""
        return TokenUsage(**self._usage.to_dict())

    @property
    def context_budget(self) -> int:
        """本次请求生效的 token 预算：默认随窗口推导，调用方可显式覆盖。"""
        return self._context_budget

    @property
    def context_char_ceiling(self) -> int:
        """随预算缩放的字符兜底上限，防止 token 估算低估时突破窗口。"""
        return self._context_char_ceiling

    def cancel(self) -> None:
        """请求停止：只在两个步骤之间生效，不打断正在执行的命令。"""
        self._cancelled = True

    # ---- 主循环 ----
    def run(
        self,
        task: str,
        history: list[BaseMessage] | None = None,
        on_event: Callable[[AgentEvent], None] | None = None,
    ) -> list[BaseMessage]:
        """执行任务，返回本轮完整消息序列（不含 system），供后续对话复用。"""
        emit = on_event or (lambda event: None)
        prompt = PROMPTS[self._mode]
        system_text = prompt.format(
            root=self._workspace.root.as_posix(),
            platform=f"{platform.system()} {platform.release()} · Python {platform.python_version()}",
        )
        if self._project_rules:
            # 项目规则紧跟基础提示词：先立项目约定，再给按需加载的 skill 清单
            system_text = f"{system_text.rstrip()}\n\n{self._project_rules}"
        if self._skill_catalog:
            system_text = f"{system_text.rstrip()}\n\n{self._skill_catalog}"
        if self._selected_skill_bodies:
            system_text = f"{system_text.rstrip()}\n\n{self._selected_skill_bodies}"
        messages: list[BaseMessage] = [
            SystemMessage(content=system_text),
            *trim_history(list(history or [])),
            HumanMessage(content=task),
        ]
        # system prompt 与工具 schema 每轮固定，先算一次作为占用基线
        base_tokens = estimate_tokens(system_text) + estimate_tokens(
            json.dumps(self._workspace.schemas(), ensure_ascii=False)
        )
        bound = self._bind_tools()

        # 每轮重新记改动；成功、失败、被停止都走 finally 结算，界面总能看到动过什么
        self._baseline = None
        self._changes = []
        self._usage = TokenUsage()
        self._workspace.reset_edits()
        try:
            for step in range(1, self._max_steps + 1):
                if self._cancelled:
                    emit(AgentEvent(E.ERROR, step=step, text=tr("agent.runtime.AgentRuntime.run.1"), ok=False))
                    return messages[1:]

                emit(AgentEvent(E.STEP, step=step, text=tr("agent.runtime.AgentRuntime.run.2", step)))

                # 每步调用模型前按 token 预算压缩旧工具输出，字符上限兜底估算低估
                messages = compact_messages(
                    messages,
                    self._context_budget,
                    self._context_char_ceiling,
                    pinned=self._workspace.pinned_tools(),
                )
                used_tokens = base_tokens + sum(message_tokens(m) for m in messages)
                emit(
                    AgentEvent(
                        E.CONTEXT,
                        step=step,
                        used_tokens=int(used_tokens),
                        window_tokens=self._context_window,
                    )
                )

                try:
                    reply = bound.invoke(messages)
                except Exception as exc:  # noqa: BLE001 - 网络/鉴权/超时都归为一类
                    raise RuntimeError(tr("agent.runtime.AgentRuntime.run.3", type(exc).__name__, exc)) from exc

                if not isinstance(reply, AIMessage):
                    reply = AIMessage(content=str(reply))
                messages.append(reply)
                self._account_usage(reply, int(used_tokens), step, emit)

                text = content_text(reply.content)
                tool_calls = list(getattr(reply, "tool_calls", None) or [])

                if not tool_calls:
                    emit(AgentEvent(E.DONE, step=step, text=text or tr("agent.runtime.AgentRuntime.run.4")))
                    return messages[1:]

                if text.strip():
                    emit(AgentEvent(E.THOUGHT, step=step, text=text))

                for call in tool_calls:
                    if self._cancelled:
                        emit(AgentEvent(E.ERROR, step=step, text=tr("agent.runtime.AgentRuntime.run.5"), ok=False))
                        return messages[1:]
                    self._handle_call(call, step, messages, emit)

            emit(
                AgentEvent(
                    E.ERROR,
                    step=self._max_steps,
                    text=tr("agent.runtime.AgentRuntime.run.6", self._max_steps),
                    ok=False,
                )
            )
            return messages[1:]
        finally:
            self._changes = self._collect_changes()

    # ---- 内部 ----
    def _bind_tools(self):
        try:
            return self._model.bind_tools(self._workspace.schemas())
        except NotImplementedError as exc:
            raise RuntimeError(
                tr("agent.runtime.AgentRuntime._bind_tools.1")
            ) from exc
        except Exception as exc:  # noqa: BLE001 - provider 校验失败也要能看懂
            raise RuntimeError(tr("agent.runtime.AgentRuntime._bind_tools.2", type(exc).__name__, exc)) from exc

    def _handle_call(
        self,
        call: dict[str, Any],
        step: int,
        messages: list[BaseMessage],
        emit: Callable[[AgentEvent], None],
    ) -> None:
        name = str(call.get("name") or "")
        args = call.get("args")
        if not isinstance(args, dict):
            args = {}
        call_id = str(call.get("id") or "")

        emit(AgentEvent(E.TOOL_CALL, step=step, tool=name, args=args))

        tool = self._workspace.get(name)
        policy = self._skill_policy
        if tool is None:
            available = tr("punctuation.list_sep").join(t.name for t in self._workspace.tools())
            result = tr("agent.runtime.AgentRuntime._handle_call.1", name, available)
        elif self._mode == "plan" and tool.requires_approval:
            result = (
                tr("agent.runtime.AgentRuntime._handle_call.2")
            )
        elif policy is not None and policy.is_denied(name):
            # 运行时拦截：模型自行 use_skill 激活的 skill，schema 已绑定，
            # 只能在调用前挡住。位置在 Plan 检查之后、审批之前，被禁工具不弹卡。
            result = policy.denied_reason(name)
        elif tool.requires_approval:
            preapproved = policy is not None and policy.is_preapproved(name, tool)
            if not preapproved:
                decision = self._ask(name, args)
                if not decision.allowed:
                    reason = decision.reason or tr("agent.runtime.AgentRuntime._handle_call.3")
                    emit(AgentEvent(E.DENIED, step=step, tool=name, args=args, text=reason, ok=False))
                    messages.append(
                        ToolMessage(
                            content=tr("agent.runtime.AgentRuntime._handle_call.4", reason),
                            tool_call_id=call_id,
                            name=name,
                        )
                    )
                    return
            self._prepare_write(tool)
            result = self._workspace.call(name, args)
        else:
            self._prepare_write(tool)
            result = self._workspace.call(name, args)

        emit(
            AgentEvent(
                E.TOOL_RESULT,
                step=step,
                tool=name,
                text=clip_text(result, EVENT_PREVIEW_CHARS),
                ok=not _is_error(result),
            )
        )
        # 带上工具名：compact_messages 靠它识别 pin_results 的结果并豁免压缩
        messages.append(ToolMessage(content=result, tool_call_id=call_id, name=name))

    def _account_usage(
        self,
        reply: AIMessage,
        prompt_tokens: int,
        step: int,
        emit: Callable[[AgentEvent], None],
    ) -> None:
        """累加这次调用的 token 并把本轮合计报给界面。

        provider 不给用量时按字符估算：输入用调用前算出的 prompt 估算值，
        输出用这条回复正文加工具参数。
        """
        usage = message_usage(reply)
        if usage is None:
            self._usage.add(prompt_tokens, int(message_tokens(reply)), approximate=True)
        else:
            self._usage.add(*usage)
        emit(
            AgentEvent(
                E.USAGE,
                step=step,
                input_tokens=self._usage.input_tokens,
                output_tokens=self._usage.output_tokens,
                approximate=self._usage.approximate,
            )
        )

    def _prepare_write(self, tool) -> None:  # noqa: ANN001 - Tool，避免多一层 import
        """执行写文件 / 命令类工具前拍一次快照：之后的变化都算这一轮的改动。"""
        if tool.danger and self._baseline is None:
            self._baseline = self._workspace.snapshot()

    def _collect_changes(self) -> list[FileChange]:
        """结算本轮改动；读盘失败时宁可不列，也不能盖掉任务本身的结果。"""
        if self._baseline is None:
            return []
        try:
            return self._workspace.file_changes(self._baseline)
        except OSError:
            return []

    def _ask(self, tool_name: str, args: dict[str, Any]) -> ApprovalDecision:
        tool = self._workspace.get(tool_name)
        source_path = ""
        extra_detail = ""
        if tool is not None and tool.approval_detail is not None:
            try:
                source_path, extra_detail = tool.approval_detail(args)
            except Exception:  # noqa: BLE001 - 只读预览失败不该阻断审批
                source_path, extra_detail = "", ""
        detail = _format_detail(args)
        if extra_detail:
            detail = f"{detail}\n\n{extra_detail}"
        request = ApprovalRequest(
            tool=tool_name,
            args=args,
            title=summarize_call(tool_name, args),
            detail=detail,
            source_path=source_path,
            allow_remember=not (tool is not None and tool.no_remember),
        )
        try:
            return self._approval.request(request)
        except Exception as exc:  # noqa: BLE001 - 审批通道异常一律按拒绝处理
            return ApprovalDecision(allowed=False, reason=tr("agent.runtime.AgentRuntime._ask.1", exc))
