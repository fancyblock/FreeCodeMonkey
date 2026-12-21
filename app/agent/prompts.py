"""Agent 的系统提示词。

Plan 与 Build 复用同一套 ReAct 循环，差别只在纪律与可用工具：
- Plan 只读：调研代码、澄清需求、产出修改计划；
- Build 可写：实际改代码并验证。

工具描述负责「什么时候用哪个工具」，这里只负责行为纪律与产出格式。
两者分工不清是 agent 表现差最常见的原因。
"""

from __future__ import annotations

from app.i18n import tr

BUILD_PROMPT = tr("agent.prompts.1")

PLAN_PROMPT = tr("agent.prompts.2")

PROMPTS = {"plan": PLAN_PROMPT, "build": BUILD_PROMPT}
