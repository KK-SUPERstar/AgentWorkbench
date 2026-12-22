"""Task, recovery and turn-verification endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from agent_workbench.api.deps import get_log, get_service
from agent_workbench.api.schemas import (
    ResolveDeliveryPayload,
    ResolveVerificationPayload,
    TaskPayload,
    TaskResumePayload,
)
from agent_workbench.api.serializers import items, to_jsonable
from agent_workbench.application.service import AppService

router = APIRouter(tags=["tasks"])


@router.get("/tasks")
async def list_tasks(
    status: str | None = Query(default=None),
    session_id: str | None = Query(default=None),
    service: AppService = Depends(get_service),
) -> dict:
    return items(service.list_tasks(status=status, session_id=session_id))


@router.get("/tasks/{task_id}")
async def get_task(task_id: str, service: AppService = Depends(get_service)) -> dict:
    task = service.get_task(task_id)
    if task is None:
        raise KeyError("任务不存在")
    return to_jsonable(task)


@router.post("/tasks")
async def create_task(payload: TaskPayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    task = service.create_task(
        title=payload.title,
        goal=payload.goal,
        owner_session_id=payload.owner_session_id,
        session_ids=payload.session_ids,
        constraints=payload.constraints,
        budget=payload.budget,
        acceptance=payload.acceptance,
        status=payload.status,
    )
    log.write("agent", "task_created", task_id=task.id, title=task.title)
    return to_jsonable(task)


@router.get("/tasks/{task_id}/sessions")
async def task_sessions(task_id: str, service: AppService = Depends(get_service)) -> dict:
    return {"items": service.task_sessions(task_id)}


@router.get("/tasks/{task_id}/usage")
async def task_usage(task_id: str, service: AppService = Depends(get_service)) -> dict:
    return to_jsonable(service.task_usage(task_id))


@router.get("/tasks/{task_id}/turns")
async def task_turns(task_id: str, service: AppService = Depends(get_service)) -> dict:
    return items(service.task_turns(task_id))


@router.get("/tasks/{task_id}/deliveries")
async def task_deliveries(task_id: str, service: AppService = Depends(get_service)) -> dict:
    return items(service.task_deliveries(task_id))


@router.get("/tasks/{task_id}/budget")
async def task_budget(task_id: str, service: AppService = Depends(get_service)) -> dict:
    if service.get_task(task_id) is None:
        raise KeyError("任务不存在")
    report = service.task_budget(task_id)
    snapshot = service.task_budget_snapshot(task_id)
    return {**report, "account": snapshot} if snapshot else report


@router.get("/tasks/{task_id}/budget-events")
async def task_budget_events(task_id: str, service: AppService = Depends(get_service)) -> dict:
    return items(service.task_budget_events(task_id))


# ---- Execution Control Plane（H4 前端契约） --------------------------------
@router.get("/tasks/{task_id}/execution-control")
async def task_execution_control(task_id: str, service: AppService = Depends(get_service)) -> dict:
    control = service.task_execution_control(task_id)
    if control is None:
        raise KeyError("任务不存在")
    return control


@router.get("/tasks/{task_id}/checkpoints")
async def task_checkpoints(task_id: str, service: AppService = Depends(get_service)) -> dict:
    return items(service.task_checkpoints(task_id))


@router.post("/tasks/{task_id}/budget-requests")
async def create_budget_request(
    task_id: str,
    payload: dict,
    service: AppService = Depends(get_service),
    log=Depends(get_log),
) -> dict:
    requested = payload.get("requested") or payload.get("requested_budget") or {}
    raw_refs = payload.get("evidence_refs")
    evidence_refs = (
        [str(item) for item in raw_refs if str(item).strip()]
        if isinstance(raw_refs, list) else []
    )
    result = service.create_budget_request(
        task_id, requested, str(payload.get("reason") or ""),
        evidence_refs=evidence_refs,
    )
    log.write("agent", "budget_request_created", level="warn", task_id=task_id)
    return result


@router.get("/tasks/{task_id}/budget-requests")
async def list_budget_requests(task_id: str, service: AppService = Depends(get_service)) -> dict:
    return items(service.list_budget_requests(task_id))


@router.post("/tasks/{task_id}/budget-requests/{request_id}/approve")
async def approve_budget_request(
    task_id: str, request_id: str, payload: dict,
    service: AppService = Depends(get_service), log=Depends(get_log),
) -> dict:
    grant = service.decide_budget_request(
        task_id, request_id, "approve", str(payload.get("reason") or "人工批准"),
        approved=payload.get("approved_budget") or {},
    )
    log.write("agent", "budget_grant_approved", level="warn", task_id=task_id)
    return grant


@router.post("/tasks/{task_id}/budget-requests/{request_id}/reject")
async def reject_budget_request(
    task_id: str, request_id: str, payload: dict,
    service: AppService = Depends(get_service), log=Depends(get_log),
) -> dict:
    grant = service.decide_budget_request(
        task_id, request_id, "reject", str(payload.get("reason") or "人工拒绝"),
    )
    log.write("agent", "budget_grant_rejected", level="warn", task_id=task_id)
    return grant


@router.post("/tasks/{task_id}/pause")
async def pause_task(
    task_id: str,
    reason: str = Query(default="用户暂停任务"),
    service: AppService = Depends(get_service),
    log=Depends(get_log),
) -> dict:
    task = service.pause_task(task_id, reason)
    log.write("agent", "task_paused", task_id=task_id, reason=reason)
    return to_jsonable(task)


@router.post("/tasks/{task_id}/resume")
async def resume_task(task_id: str, payload: TaskResumePayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    task = await service.resume_task(
        task_id, budget_action=payload.budget_action, budget_percent=payload.budget_percent,
    )
    log.write(
        "audit", "task_resumed", level="warn" if payload.budget_action else "info",
        task_id=task_id, budget_action=payload.budget_action,
    )
    return to_jsonable(task)


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(
    task_id: str,
    reason: str = Query(default="用户取消任务"),
    service: AppService = Depends(get_service),
    log=Depends(get_log),
) -> dict:
    task = service.cancel_task(task_id, reason)
    log.write("audit", "task_cancelled", level="warn", task_id=task_id, reason=reason)
    return to_jsonable(task)


@router.get("/tasks-recovery")
async def tasks_needing_recovery(service: AppService = Depends(get_service)) -> dict:
    return items(service.tasks_needing_recovery())


# ---- uncertain deliveries -----------------------------------------------
@router.get("/recovery/uncertain")
async def uncertain_deliveries(service: AppService = Depends(get_service)) -> dict:
    return items(service.uncertain_deliveries())


@router.get("/recovery/{delivery_id}/actions")
async def recovery_actions(delivery_id: str, service: AppService = Depends(get_service)) -> dict:
    return items(service.recovery_actions(delivery_id))


@router.get("/recovery/{delivery_id}/effects")
async def external_effects(delivery_id: str, service: AppService = Depends(get_service)) -> dict:
    return items(service.external_effects(delivery_id))


@router.post("/recovery/{delivery_id}/resolve")
async def resolve_delivery(delivery_id: str, payload: ResolveDeliveryPayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    result = await service.resolve_uncertain_delivery(
        delivery_id, payload.action, note=payload.note, force=payload.force,
    )
    log.write(
        "audit", "uncertain_delivery_resolved", level="warn",
        delivery_id=delivery_id, action=payload.action, force=payload.force,
    )
    return to_jsonable(result)


# ---- turn verification ---------------------------------------------------
@router.get("/verifications/pending")
async def pending_verifications(service: AppService = Depends(get_service)) -> dict:
    return items(service.pending_turn_verifications())


@router.post("/verifications/{turn_id}/resolve")
async def resolve_verification(turn_id: str, payload: ResolveVerificationPayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    service.resolve_turn_verification(turn_id, payload.status, note=payload.note)
    log.write("audit", "turn_verification_resolved", level="warn", turn_id=turn_id, status=payload.status)
    return {"ok": True}


# ---- 双层任务规划 + 事件级阶段同步 -----------------------------------------
@router.get("/tasks/{task_id}/plan")
async def get_task_plan(task_id: str, service: AppService = Depends(get_service)) -> dict:
    return to_jsonable(service.task_plan(task_id))


@router.put("/tasks/{task_id}/plan/baseline")
async def set_task_plan_baseline(
    task_id: str, payload: dict, service: AppService = Depends(get_service), log=Depends(get_log),
) -> dict:
    result = service.set_task_baseline(task_id, payload)
    log.write("agent", "plan_baseline_set", task_id=task_id, version=(result.get("baseline") or {}).get("version"))
    return to_jsonable(result)


@router.post("/tasks/{task_id}/plan/baseline/decision")
async def decide_task_plan_baseline(
    task_id: str, payload: dict, service: AppService = Depends(get_service), log=Depends(get_log),
) -> dict:
    result = service.decide_task_baseline(
        task_id,
        decision=str(payload.get("decision") or ""),
        reason=str(payload.get("reason") or ""),
    )
    log.write(
        "audit", "plan_baseline_decided", task_id=task_id,
        decision=payload.get("decision"),
        version=(result.get("baseline") or {}).get("version"),
    )
    return to_jsonable(result)


@router.put("/tasks/{task_id}/plan/settings")
async def set_task_plan_settings(
    task_id: str, payload: dict, service: AppService = Depends(get_service), log=Depends(get_log),
) -> dict:
    result = service.set_task_plan_settings(task_id, payload)
    log.write(
        "agent", "plan_settings_updated", task_id=task_id,
        auto_approve_agent_plan=bool(payload.get("auto_approve_agent_plan")),
        approval_policy=result.get("approval_policy"),
        approver_session_id=result.get("approver_session_id"),
        requires_human_approval=result.get("requires_human_approval"),
    )
    return to_jsonable(result)


@router.post("/tasks/{task_id}/plan/lock")
async def lock_task_plan(
    task_id: str, payload: dict, service: AppService = Depends(get_service), log=Depends(get_log),
) -> dict:
    result = service.lock_task_baseline(
        task_id, locked=bool(payload.get("locked", True)), item_id=payload.get("item_id"),
    )
    log.write("agent", "plan_baseline_lock", task_id=task_id, locked=bool(payload.get("locked", True)), item_id=payload.get("item_id"))
    return to_jsonable(result)


@router.post("/tasks/{task_id}/plan/proposals/{item_id}/decision")
async def decide_task_plan_proposal(
    task_id: str, item_id: str, payload: dict,
    service: AppService = Depends(get_service), log=Depends(get_log),
) -> dict:
    result = service.decide_task_plan_proposal(
        task_id, item_id,
        decision=str(payload.get("decision") or ""),
        reason=str(payload.get("reason") or ""),
    )
    log.write("audit", "plan_proposal_decided", task_id=task_id, item_id=item_id, decision=payload.get("decision"))
    return to_jsonable(result)


@router.get("/tasks/{task_id}/stages")
async def get_task_stages(task_id: str, service: AppService = Depends(get_service)) -> dict:
    return to_jsonable(service.task_stage_sync(task_id))


@router.put("/tasks/{task_id}/stages")
async def set_task_stages(
    task_id: str, payload: dict, service: AppService = Depends(get_service), log=Depends(get_log),
) -> dict:
    from agent_workbench.runtime.task_planning import StreamVersionConflict
    from fastapi import HTTPException

    try:
        result = await service.set_task_stages(task_id, payload)
    except StreamVersionConflict as exc:
        raise HTTPException(status_code=409, detail={"code": "stream_version_conflict", "message": str(exc)}) from exc
    log.write("agent", "task_stages_planned", task_id=task_id, events=len(result.get("events") or []))
    return to_jsonable({**result, "stage_sync": service.task_stage_sync(task_id)})


@router.post("/tasks/{task_id}/stages/{stage_id}/artifact")
async def submit_task_stage_artifact(
    task_id: str, stage_id: str, payload: dict,
    service: AppService = Depends(get_service), log=Depends(get_log),
) -> dict:
    from agent_workbench.runtime.task_planning import StreamVersionConflict
    from fastapi import HTTPException

    try:
        result = await service.submit_task_artifact(task_id, stage_id, payload)
    except StreamVersionConflict as exc:
        raise HTTPException(status_code=409, detail={"code": "stream_version_conflict", "message": str(exc)}) from exc
    log.write("agent", "stage_artifact_submitted", task_id=task_id, stage_id=stage_id)
    return to_jsonable({**result, "stage_sync": service.task_stage_sync(task_id)})


@router.post("/tasks/{task_id}/stages/{stage_id}/decision")
async def decide_task_stage(
    task_id: str, stage_id: str, payload: dict,
    service: AppService = Depends(get_service), log=Depends(get_log),
) -> dict:
    from agent_workbench.runtime.task_planning import StreamVersionConflict
    from fastapi import HTTPException

    try:
        result = await service.decide_task_stage(task_id, stage_id, payload)
    except StreamVersionConflict as exc:
        raise HTTPException(status_code=409, detail={"code": "stream_version_conflict", "message": str(exc)}) from exc
    log.write(
        "audit", "stage_review_decided", level="warn", task_id=task_id,
        stage_id=stage_id, decision=payload.get("decision"), revision=payload.get("revision"),
    )
    return to_jsonable({**result, "stage_sync": service.task_stage_sync(task_id)})


@router.get("/tasks/{task_id}/repo")
async def get_task_repo(task_id: str, service: AppService = Depends(get_service)) -> dict:
    from fastapi import HTTPException
    try:
        return to_jsonable(service.get_task_repo(task_id))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"code": "repo_mapping_invalid", "message": str(exc)}) from exc


@router.put("/tasks/{task_id}/repo")
async def set_task_repo(
    task_id: str, payload: dict, service: AppService = Depends(get_service), log=Depends(get_log),
) -> dict:
    from fastapi import HTTPException
    try:
        result = service.set_task_repo(task_id, payload)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"code": "repo_mapping_invalid", "message": str(exc)}) from exc
    log.write("audit", "task_repo_mapping_set", task_id=task_id, repo_required=bool(payload.get("repo_required")))
    return to_jsonable({**result, "stage_sync": service.task_stage_sync(task_id)})


@router.post("/tasks/{task_id}/push")
async def push_task_gate(
    task_id: str, service: AppService = Depends(get_service), log=Depends(get_log),
) -> dict:
    from fastapi import HTTPException
    try:
        result = await service.push_task(task_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": str(exc)}) from exc
    log.write(
        "audit", "task_push_gate", level="info" if result.get("status") in ("pushed", "already_pushed") else "warn",
        task_id=task_id, status=result.get("status"), reasons=result.get("reasons") or [],
    )
    return to_jsonable({**result, "stage_sync": service.task_stage_sync(task_id)})


@router.post("/tasks/{task_id}/revert")
async def revert_task_push(
    task_id: str, payload: dict, service: AppService = Depends(get_service), log=Depends(get_log),
) -> dict:
    from fastapi import HTTPException
    try:
        result = await service.revert_task_push(task_id, payload)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": str(exc)}) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail={"code": "revert_rejected", "message": str(exc)}) from exc
    log.write(
        "audit", "task_push_reverted", level="warn", task_id=task_id,
        commit=payload.get("commit"), new_commit=result.get("new_commit"),
    )
    return to_jsonable({**result, "stage_sync": service.task_stage_sync(task_id)})


@router.post("/tasks/{task_id}/stages/{stage_id}/resume")
async def resume_task_stage(
    task_id: str, stage_id: str, payload: dict | None = None,
    service: AppService = Depends(get_service), log=Depends(get_log),
) -> dict:
    from agent_workbench.runtime.task_planning import StreamVersionConflict
    from fastapi import HTTPException

    try:
        result = await service.resume_task_stage(
            task_id, stage_id, reason=str((payload or {}).get("reason") or "human_resume"),
        )
    except StreamVersionConflict as exc:
        raise HTTPException(status_code=409, detail={"code": "stream_version_conflict", "message": str(exc)}) from exc
    log.write("audit", "stage_resumed", level="warn", task_id=task_id, stage_id=stage_id)
    return to_jsonable({**result, "stage_sync": service.task_stage_sync(task_id)})