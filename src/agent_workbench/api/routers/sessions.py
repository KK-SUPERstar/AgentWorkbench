"""Session, chat, permission and event-query endpoints.

This router is the functional core of the desktop UI: session list, chat
history, streaming triggers, stop, workspace binding, permissions and the
aggregated context payload that the Flutter shell loads per session.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from agent_workbench.api.deps import get_log, get_service
from agent_workbench.api.schemas import (
    MessagePayload,
    PermissionPayload,
    SessionPatch,
    SessionPayload,
    WorkspacePayload,
)
from agent_workbench.api.serializers import items, to_jsonable
from agent_workbench.application.service import AppService

router = APIRouter(tags=["sessions"])


@router.get("/sessions")
async def list_sessions(
    include_archived: bool = Query(default=False),
    search: str = Query(default=""),
    service: AppService = Depends(get_service),
) -> dict:
    return items(service.list_sessions(include_archived=include_archived, search=search))


@router.get("/sessions/{session_id}")
async def get_session(session_id: str, service: AppService = Depends(get_service)) -> dict:
    session = service.get_session(session_id)
    if session is None:
        raise KeyError("会话不存在")
    return to_jsonable(session)


@router.post("/sessions")
async def create_session(payload: SessionPayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    data = payload.model_dump(exclude_none=True)
    session = service.create_session(**data)
    log.write(
        "agent", "session_created", session_id=session.id,
        adapter_type=session.adapter_type, agent_id=session.agent_id,
        workspace=session.workspace_path,
    )
    log.write("audit", "session_created", session_id=session.id, adapter_type=session.adapter_type)
    return to_jsonable(session)


@router.patch("/sessions/{session_id}")
async def update_session(session_id: str, patch: SessionPatch, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    current = service.get_session(session_id)
    if current is None:
        raise KeyError("会话不存在")
    data = patch.model_dump(exclude_unset=True)
    for key, value in data.items():
        if key == "permissions" and value is not None:
            # G3：PATCH 权限必须走提权闸门（grant 落库），禁止只改
            # session.permissions 而绕过授权审计——与授权端点同一口径。
            current_perms = dict(current.permissions or {})
            for perm_key, perm_value in value.items():
                if bool(perm_value):
                    current_perms[perm_key] = True
                    if not bool(current_perms.get(perm_key, False)) and not bool(
                        (current.permissions or {}).get(perm_key, False)
                    ):
                        # 相对 agent 默认的提升：必须落 grant 审计行
                        base = current.agent_snapshot.get("permissions") if current.agent_snapshot else {}
                        if not bool(base.get(perm_key, False)):
                            service.repo.sessions.grant_permission(
                                session_id, perm_key, granted_by="user",
                                reason="PATCH 会话权限显式授权",
                            )
                else:
                    current_perms.pop(perm_key, None)
            current.permissions = current_perms
        elif key in ("session_overrides", "tool_policy") and value is not None:
            current_value = dict(getattr(current, key) or {})
            current_value.update(dict(value))
            setattr(current, key, current_value)
        else:
            setattr(current, key, value)
    updated = service.update_session(current)
    log.write("audit", "session_updated", session_id=session_id, fields=sorted(data))
    return to_jsonable(updated)


@router.post("/sessions/{session_id}/workspace")
async def set_workspace(session_id: str, payload: WorkspacePayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    session = service.set_session_workspace(session_id, payload.workspace_path, reason=payload.reason)
    log.write("audit", "workspace_changed", session_id=session_id, workspace=payload.workspace_path, reason=payload.reason)
    return to_jsonable(session)


@router.get("/sessions/{session_id}/permissions")
async def session_permissions(session_id: str, service: AppService = Depends(get_service)) -> dict:
    session = service.get_session(session_id)
    if session is None:
        raise KeyError("会话不存在")
    return {
        "permissions": to_jsonable(session.permissions or {}),
        "grants": to_jsonable(service.session_permission_grants(session_id)),
    }


@router.post("/sessions/{session_id}/permissions")
async def authorize_permission(session_id: str, payload: PermissionPayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    session = service.authorize_session_permission(session_id, payload.permission)
    log.write("audit", "permission_granted", level="warn", session_id=session_id, permission=payload.permission)
    return to_jsonable(session)


@router.delete("/sessions/{session_id}/permissions/{permission}")
async def revoke_permission(session_id: str, permission: str, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    session = service.revoke_session_permission(session_id, permission)
    log.write("audit", "permission_revoked", level="warn", session_id=session_id, permission=permission)
    return to_jsonable(session)


@router.post("/sessions/{session_id}/archive")
async def archive_session(session_id: str, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    service.archive_session(session_id)
    log.write("audit", "session_archived", session_id=session_id)
    return {"ok": True}


@router.post("/sessions/{session_id}/unarchive")
async def unarchive_session(
    session_id: str,
    restore_subscriptions: bool = Query(default=False),
    service: AppService = Depends(get_service),
    log=Depends(get_log),
) -> dict:
    service.unarchive_session(session_id, restore_subscriptions=restore_subscriptions)
    log.write("audit", "session_unarchived", session_id=session_id)
    return {"ok": True}


@router.delete("/sessions/{session_id}")
async def delete_session(
    session_id: str,
    memory_mode: str = Query(default="keep"),
    service: AppService = Depends(get_service),
    log=Depends(get_log),
) -> dict:
    await service.delete_session(session_id, memory_mode=memory_mode)
    log.write("audit", "session_deleted", level="warn", session_id=session_id, memory_mode=memory_mode)
    return {"ok": True}


@router.post("/sessions/{session_id}/messages")
async def send_message(session_id: str, payload: MessagePayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    session = service.get_session(session_id)
    if session is None:
        raise KeyError("会话不存在")
    if not payload.text.strip():
        raise ValueError("消息不能为空")
    # 规格 §12：画布引用服务端核验（owner/workspace/revision/节点），失败 409。
    canvas_refs = None
    if payload.canvas_refs:
        try:
            canvas_refs = service.canvas.validate_canvas_refs(session_id, payload.canvas_refs)
        except Exception as exc:  # noqa: BLE001 - 统一转 409
            raise ValueError(f"画布引用无效：{exc}") from exc
    service.send_message(session_id, payload.text, canvas_refs=canvas_refs)
    log.write("agent", "message_submitted", session_id=session_id, chars=len(payload.text),
              canvas_refs=len(canvas_refs or []))
    return {"ok": True, "session_id": session_id}


@router.post("/sessions/{session_id}/stop")
async def stop_session(session_id: str, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    accepted = service.stop_session(session_id)
    log.write("agent", "stop_requested", session_id=session_id, accepted=accepted)
    return {"ok": True, "accepted": bool(accepted)}


@router.post("/contexts/{context_id}/cancel")
async def cancel_context(context_id: str, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    """按执行上下文取消（G08：不按 agent_id 查找，不误取消同员工其他会话）。"""
    accepted = service.runtime.cancel_context(context_id)
    log.write("agent", "context_cancelled", context_id=context_id, accepted=accepted)
    return {"ok": True, "accepted": bool(accepted)}


@router.post("/sessions/{session_id}/retry")
async def retry_turn(
    session_id: str,
    turn_id: str | None = Query(default=None),
    service: AppService = Depends(get_service),
    log=Depends(get_log),
) -> dict:
    """Re-send the original user prompt of a failed turn (UI parity)."""
    messages = service.messages(session_id)
    text = ""
    if turn_id:
        for message in reversed(list(messages)):
            if getattr(message, "role", "") == "user" and str(getattr(message, "turn_id", "") or "") == str(turn_id):
                text = str(getattr(message, "content", "") or "")
                break
    if not text:
        for message in reversed(list(messages)):
            if getattr(message, "role", "") == "user":
                text = str(getattr(message, "content", "") or "")
                break
    if not text.strip():
        raise ValueError("未找到可重试的用户消息")
    service.send_message(session_id, text)
    log.write("agent", "turn_retried", session_id=session_id, turn_id=turn_id)
    return {"ok": True, "sent": True}


@router.post("/sessions/{session_id}/continue")
async def continue_turn(session_id: str, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    service.send_message(session_id, "继续")
    log.write("agent", "turn_continued", session_id=session_id)
    return {"ok": True, "sent": True}


@router.get("/sessions/{session_id}/messages")
async def messages(
    session_id: str,
    limit: int = Query(default=500, ge=1, le=5000),
    offset: int = Query(default=0, ge=0),
    before: str | None = Query(default=None),
    tail: bool = Query(default=False),
    service: AppService = Depends(get_service),
) -> dict:
    if service.get_session(session_id) is None:
        raise KeyError("会话不存在")
    rows = list(service.messages(session_id))
    total = len(rows)
    if before:
        # 游标分页：返回严格早于 before 的最近 limit 条（前端向上翻页用）。
        index = next((i for i, row in enumerate(rows) if getattr(row, "id", None) == before), None)
        if index is None:
            window: list = []
            has_more = False
        else:
            window = rows[max(0, index - limit): index]
            # index == limit 时窗口正好覆盖 [0, limit)，没有更早的，不能报 has_more。
            has_more = index > limit
    elif tail:
        # 首屏只要最近一段，避免一次性拉全量把内存和渲染都拖垮。
        window = rows[-limit:]
        has_more = total > limit
    else:
        window = rows[offset: offset + limit]
        has_more = offset + limit < total
    return {"items": to_jsonable(window), "total": total, "has_more": has_more}


@router.get("/sessions/{session_id}/tool-calls")
async def tool_calls(session_id: str, service: AppService = Depends(get_service)) -> dict:
    if service.get_session(session_id) is None:
        raise KeyError("会话不存在")
    return items(service.tool_calls(session_id))


@router.get("/sessions/{session_id}/events")
async def execution_events(
    session_id: str,
    kind: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=2000),
    service: AppService = Depends(get_service),
) -> dict:
    return items(service.execution_events(session_id, kind=kind, limit=limit))


@router.get("/sessions/{session_id}/metrics")
async def session_metrics(session_id: str, service: AppService = Depends(get_service)) -> dict:
    """Real runtime metrics for the composer bar.

    Unavailable fields are null (the UI shows —, never fake numbers):
    - tok/s needs generation wall-time; no endpoint exposes it.
    - context usage needs live conversation length; not exposed either.
    """
    import json

    session = service.get_session(session_id)
    if session is None:
        raise KeyError("会话不存在")
    repo = service.repo
    turns = repo.turns.list_by_session(session_id, limit=500)
    turn_count = len(turns)
    steps = 0
    for turn in turns:
        usage = turn.usage or {}
        if isinstance(usage, str):
            try:
                usage = json.loads(usage)
            except ValueError:
                usage = {}
        steps += int(usage.get("requests") or 0) + int(usage.get("tool_calls") or 0)
    try:
        from agent_workbench.runtime.budget import UsageAggregationService

        summary = UsageAggregationService(repo).usage_summary(
            scope_kind="session", scope_id=session_id,
        )
    except Exception:  # noqa: BLE001 - metrics must never break the composer
        summary = None
    return {
        "session_id": session_id,
        "turn_count": turn_count,
        "step_count": steps,
        "usage": summary,
        "tok_per_second": None,
        "context_usage": None,
    }


@router.get("/sessions/{session_id}/pending")
async def pending(session_id: str, service: AppService = Depends(get_service)) -> dict:
    return {"session_id": session_id, "pending": service.pending_count(session_id)}


@router.get("/sessions/{session_id}/errors")
async def turn_errors(
    session_id: str,
    limit: int = Query(default=50, ge=1, le=500),
    service: AppService = Depends(get_service),
) -> dict:
    if service.get_session(session_id) is None:
        raise KeyError("会话不存在")
    return {
        "items": to_jsonable(service.list_turn_errors(session_id, limit=limit)),
        "latest": to_jsonable(service.latest_turn_error(session_id)),
    }


@router.get("/sessions/{session_id}/context")
async def session_context(session_id: str, service: AppService = Depends(get_service)) -> dict:
    """One round-trip for everything the workbench header/composer needs."""
    session = service.get_session(session_id)
    if session is None:
        raise KeyError("会话不存在")
    try:
        memory_context = await service.memory_context(session_id=session_id)
    except Exception as exc:  # noqa: BLE001 - context must never break the shell
        memory_context = ""
    task = None
    task_id = (session.session_overrides or {}).get("task_id")
    if task_id:
        task = service.get_task(str(task_id))
    return {
        "session": to_jsonable(session),
        "permissions": to_jsonable(session.permissions or {}),
        "grants": to_jsonable(service.session_permission_grants(session_id)),
        "subscriptions": to_jsonable(service.list_subscriptions(session_id)),
        "subscription_status": to_jsonable(service.subscription_status(session_id)),
        "collaborations": to_jsonable(service.active_collaborations(session_id)),
        "signals": to_jsonable(service.signals_for_session(session_id)),
        "open_question": to_jsonable(service.open_session_question(session_id)),
        "task": to_jsonable(task),
        "pending": service.pending_count(session_id),
        "latest_error": to_jsonable(service.latest_turn_error(session_id)),
        "memory": {
            "authorized": service.memory_authorized(session_id),
            "enabled": bool(session.memory_enabled),
            "context_preview": memory_context[:4000],
        },
        "supervisor": to_jsonable(service.supervisor_for_session(session_id)),
    }