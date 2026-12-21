"""群组验收工具（G2）。

只有群组会话会注入 `group_verdict` 回调；单聊与普通协作里该工具不会被注册，
所以模型无法在群组之外调用它。是否"末位成员"由运行时校验，模型的自我认知
不作为授权依据。
"""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic_ai import RunContext

from agent_workbench.tools.context import SessionDeps


def _json(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False)


async def report_verdict(
    ctx: RunContext[SessionDeps], accepted: bool, reason: str = "",
) -> str:
    """提交本群组的最终验收结论。

    只有群组发言顺序的最后一位成员可以调用。accepted=true 会立即结束整个群组
    编排；accepted=false 会带着 reason 进入下一轮。

    Args:
        accepted: 任务是否通过最终验收。
        reason: 判定依据；驳回时写清需要修复什么，会原样进入下一轮接力头。
    """
    deps = ctx.deps
    if deps.group_verdict is None:
        return _json({"status": "denied", "error": "当前会话不在群组编排中"})
    if not deps.group_is_last_speaker:
        return _json({
            "status": "denied",
            "error": "只有发言顺序最后一位成员可以提交最终验收",
        })
    result = await deps.group_verdict(bool(accepted), reason or "")
    return _json(result)


async def report_done_criteria(
    ctx: RunContext[SessionDeps],
    satisfied: bool,
    evidence: str = "",
) -> str:
    """上报你这一棒的完成判据自报（D-1 聚合验收）。

    群组任务模式的每位发言成员完成后都应调用本工具，最后一位成员在调用
    report_verdict 之前也必须调用；末位验收会聚合本轮全部成员的自报：
    全部成员均已自报且 satisfied=true 才能通过，否则强制驳回并写明缺口。
    satisfied=false 时会暂停自动接力等待人工处理（与结构化意图 blocked 合流）。

    Args:
        satisfied: 你的职责部分是否已满足完成判据。
        evidence: 完成证据（测试命令与结果、改动文件、验收点对照等）。
    """
    deps = ctx.deps
    if deps.done_criteria_report is None:
        return _json({"status": "denied", "error": "当前会话不在群组任务模式的完成判据自报上下文中"})
    result = await deps.done_criteria_report(bool(satisfied), evidence or "")
    return _json(result)


async def report_intent(
    ctx: RunContext[SessionDeps],
    status: Literal["blocked", "need_info", "handoff"],
    reason: str = "",
    details: str = "",
) -> str:
    """上报你在群组任务 / 自动接力协作中的显式意图状态（结构化意图）。

    不要用普通文本代替这个工具调用：
    - blocked：你受阻，无法推进自己的职责部分（接力/协作会暂停，等待人工处理）；
    - need_info：你需要发起者/用户补充信息或澄清（接力/协作会暂停，等待人工处理）；
    - handoff：你已按完成判据完成这一部分，显式声明交接给下一位（接力照常继续）。

    Args:
        status: blocked（受阻）| need_info（需要澄清）| handoff（声明交接）。
        reason: 一句话说明原因 / 你需要什么 / 你交接了什么。
        details: 可选补充说明（缺失的信息、阻塞点、交接物说明等）。
    """
    deps = ctx.deps
    if deps.group_intent_signal is None:
        return _json({"status": "denied", "error": "当前会话不在群组任务 / 自动接力协作中，不能上报意图状态"})
    result = await deps.group_intent_signal(str(status), reason or "", details or "")
    return _json(result)
