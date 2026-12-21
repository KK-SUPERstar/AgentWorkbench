"""Agent tools for double-layer planning + event-sourced stage reviews.

Only exposed when the current turn is attached to a task with planning context
(`SessionDeps.planning` + `planning_task_id`). All calls delegate to the same
`TaskPlanningService` used by HTTP APIs, so agent and human share one stream,
revision lock and projection.
"""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic_ai import RunContext

from agent_workbench.tools.context import SessionDeps


def _json(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _guard(ctx: RunContext[SessionDeps]) -> tuple[Any, str] | str:
    deps = ctx.deps
    service = getattr(deps, "planning", None)
    task_id = getattr(deps, "planning_task_id", None)
    if service is None or not task_id:
        return _json({"status": "denied", "error": "当前会话没有关联任务的规划/阶段上下文"})
    return service, str(task_id)


async def create_task_plan(
    ctx: RunContext[SessionDeps],
    items: list[dict[str, str]],
    reason: str = "",
) -> str:
    """在尚无生效基线时，由 agent 自主提交完整 v1 基线提案。

    只有当前没有生效/待审批基线时可用；已有基线请改用 propose_plan_update。
    默认生成 pending_approval，等待人工在任务规划面板批准；若任务显式开启
    auto_approve_agent_plan，则自动批准并记录 approved_by=auto（基线仍不可变、
    版本化，并锁定后续 agent 修改为提案）。producer/reviewer 角色与身份隔离
    不在此处指定，仍由独立阶段规划与校验约束。

    Args:
        items: 完整计划条目数组，每项 {"title": 标题, "criteria": 完成判据(可选)}。
        reason: 为什么提出这份完整规划（进入事件与审批界面）。
    """
    guarded = _guard(ctx)
    if isinstance(guarded, str):
        return guarded
    service, task_id = guarded
    try:
        creator = getattr(service, "create_agent_baseline_async", None)
        if creator is not None:
            result = await creator(
                task_id, items=items, actor_session_id=ctx.deps.session_id, reason=reason,
            )
        else:
            result = service.create_agent_baseline(
                task_id, items=items, actor_session_id=ctx.deps.session_id, reason=reason,
            )
    except Exception as exc:  # noqa: BLE001
        return _json({"status": "error", "error": str(exc)})
    return _json({
        "status": "ok",
        "pending_approval": bool(result.get("pending_approval")),
        "auto_approved": bool(result.get("auto_approved")),
        "review_requested": bool(result.get("review_requested")),
        "approval_policy": result.get("approval_policy"),
        "approver_session_id": result.get("approver_session_id"),
        "baseline": result.get("baseline"),
        "event_seq": (result.get("event") or {}).get("seq"),
        "plan": result,
    })


async def decide_task_baseline(
    ctx: RunContext[SessionDeps],
    decision: Literal["accept", "reject", "escalate"],
    reason: str = "",
) -> str:
    """指定只读审批 agent 对当前待审批基线提案做出裁决（仅审批者可调用）。

    - accept：批准并锁定基线（事件 approved_by=agent，actor=当前审批 session）；
    - reject：驳回提案，提案者需重新提交完整提案；
    - escalate：有疑虑或证据不足时升级给人工裁决（不硬开辩论/共识）。
    仅当当前任务 approval_policy=agent_reviewer、当前会话是指定 approver、
    且不是提案者本人时可用；审批过程只读，不能修改文件或计划设置。
    """
    guarded = _guard(ctx)
    if isinstance(guarded, str):
        return guarded
    service, task_id = guarded
    try:
        decider = getattr(service, "decide_agent_baseline_async", None)
        kwargs = {
            "decision": decision, "reason": reason, "actor_session_id": ctx.deps.session_id,
        }
        if decider is not None:
            result = await decider(task_id, **kwargs)
        else:
            result = service.decide_agent_baseline(task_id, **kwargs)
    except Exception as exc:  # noqa: BLE001
        return _json({"status": "error", "error": str(exc)})
    return _json({
        "status": "ok",
        "decision": result.get("decision"),
        "escalated": bool(result.get("escalated")),
        "baseline_decided": result.get("baseline_decided"),
        "event_seq": (result.get("event") or {}).get("seq"),
        "approval_policy": result.get("approval_policy"),
        "plan": result,
    })


async def propose_plan_update(
    ctx: RunContext[SessionDeps],
    action: Literal["add", "revise", "drop"],
    title: str = "",
    criteria: str = "",
    target_item_id: str | None = None,
    reason: str = "",
    auto_accept: bool = False,
) -> str:
    """向任务计划追加/修订/软删一条条目（agent 迭代，不直接改人工基线）。

    基线与条目不可变/版本化；若条目或基线被锁定，或 auto_accept=false，本次修改会
    生成待人工审批的提案（plan.proposal_decided 后生效）。尚无基线时请先调用
    create_task_plan（本工具会报错，不会绕过基线机制）。修改前请说明原因。

    Args:
        action: add / revise / drop。
        title: 新增或修订后的标题；drop 时可省略。
        criteria: 完成判据（可选）。
        target_item_id: revise/drop 必填，目标计划条目 id。
        reason: 修改原因（会进入计划事件与 UI 审批卡片）。
        auto_accept: 仅在未锁定且明确安全时使用 true；锁定条目会被强制转为待审批。
    """
    guarded = _guard(ctx)
    if isinstance(guarded, str):
        return guarded
    service, task_id = guarded
    try:
        result = service.propose_plan_item(
            task_id, action=action, title=title, criteria=criteria,
            target_item_id=target_item_id, reason=reason,
            actor_session_id=ctx.deps.session_id, auto_accept=auto_accept,
        )
    except Exception as exc:  # noqa: BLE001
        return _json({"status": "error", "error": str(exc)})
    return _json({
        "status": "ok",
        "applied": result["applied"],
        "pending_approval": result["pending_approval"],
        "item": result["item"],
        "event_seq": result["event"]["seq"],
    })


async def submit_stage_artifact(
    ctx: RunContext[SessionDeps],
    stage_id: str,
    ref: str = "",
    summary: str = "",
    commit_sha: str | None = None,
    revision: int | None = None,
    intent_ref: str | None = None,
    changed_paths: list[str] | None = None,
    request_review: bool = False,
) -> str:
    """提交当前阶段的产出（artifact.submitted，revision 由版本锁单调递增）。

    Args:
        stage_id: 阶段 id（见上下文中的 <stage-sync>）。
        ref: 产出引用（文件路径 / commit / 附件 / 交付物标识）。
        summary: 产出摘要与证据。
        revision: 可选，必须等于当前 revision+1；过期会被 revision lock 拒绝。
        intent_ref: 触发本阶段的 stage.unlocked / rework.requested 事件 intent_ref
            （见 <stage-sync> 的 intent_ref，因果一致性规则必检）。
        changed_paths: 本次改动仓库相对路径列表；声明了 scope_paths 的阶段必须提供
            （或提供可解析 diff 的 commit_sha）。
        request_review: 是否同一事务顺带发起评审（等价于再调 request_stage_review）。
    """
    guarded = _guard(ctx)
    if isinstance(guarded, str):
        return guarded
    service, task_id = guarded
    try:
        result = await service.submit_artifact_async(
            task_id, stage_id, ref=ref, summary=summary,
            commit_sha=commit_sha, revision=revision,
            intent_ref=intent_ref, changed_paths=changed_paths or [],
            actor_session_id=ctx.deps.session_id, actor_source="agent",
            request_review=request_review,
        )
    except Exception as exc:  # noqa: BLE001
        return _json({"status": "error", "error": str(exc)})
    events = result.get("events") or []
    return _json({
        "status": "ok",
        "stage_id": stage_id,
        "revision": result.get("events", [{}])[0].get("revision"),
        "stream_version": result.get("stream_version"),
        "events": [e["kind"] for e in events],
        "correlation_id": events[0].get("correlation_id") if events else None,
    })


async def request_stage_review(
    ctx: RunContext[SessionDeps],
    stage_id: str,
    revision: int | None = None,
) -> str:
    """对当前 revision 发起阶段评审（review.requested）。

    Args:
        stage_id: 阶段 id。
        revision: 可选；必须与阶段当前 revision 一致，否则被版本锁拒绝。
    """
    guarded = _guard(ctx)
    if isinstance(guarded, str):
        return guarded
    service, task_id = guarded
    try:
        result = await service.request_review_async(
            task_id, stage_id, revision=revision,
            actor_session_id=ctx.deps.session_id, actor_source="agent",
        )
    except Exception as exc:  # noqa: BLE001
        return _json({"status": "error", "error": str(exc)})
    return _json({
        "status": "ok",
        "stage_id": stage_id,
        "revision": revision,
        "stream_version": result.get("stream_version"),
        "events": [e["kind"] for e in result.get("events", [])],
    })


async def decide_stage_review(
    ctx: RunContext[SessionDeps],
    stage_id: str,
    revision: int,
    decision: Literal["pass", "rework", "reject"],
    reason: str = "",
    failed_criteria: str = "",
    expected_change: str = "",
    rollback_to_stage_id: str | None = None,
    replan: bool = False,
) -> str:
    """提交阶段评审结论（review.decided），必须绑定当前 revision。

    - pass：阶段通过并解锁后续/任务完成；
    - rework：携带反馈历史投递给 producer 返工，超过 max_rework 自动升级暂停；
    - reject：必须提供 rollback_to_stage_id 或 replan=true；超过上限自动升级暂停。

    Args:
        stage_id: 阶段 id。
        revision: 被评审的产出 revision（必须等于阶段当前 revision）。
        decision: pass / rework / reject。
        reason: 评审理由。
        failed_criteria: 未通过的验收条款（可用分号分隔）。
        expected_change: 返工时要求 producer 做的具体修改。
        rollback_to_stage_id: reject 时回滚到的目标阶段 id。
        replan: reject 且需要人工重新规划时置 true。
    """
    guarded = _guard(ctx)
    if isinstance(guarded, str):
        return guarded
    service, task_id = guarded
    feedback = {
        "reason": (reason or "").strip(),
        "failed_criteria": [c.strip() for c in (failed_criteria or "").split(";") if c.strip()],
        "expected_change": (expected_change or "").strip(),
    }
    try:
        result = await service.decide_review_async(
            task_id, stage_id, int(revision), decision,
            feedback=feedback, rollback_to_stage_id=rollback_to_stage_id,
            replan=replan, actor_session_id=ctx.deps.session_id, actor_source="agent",
        )
    except Exception as exc:  # noqa: BLE001
        return _json({"status": "error", "error": str(exc)})
    return _json({
        "status": "ok",
        "stage_id": stage_id,
        "revision": int(revision),
        "decision": decision,
        "stream_version": result.get("stream_version"),
        "events": [e["kind"] for e in result.get("events", [])],
    })