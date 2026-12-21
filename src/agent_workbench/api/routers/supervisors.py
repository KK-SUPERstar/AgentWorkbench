"""Supervisor endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from agent_workbench.api.deps import get_log, get_service
from agent_workbench.api.schemas import SupervisorPayload, SupervisorQuestionPayload
from agent_workbench.api.serializers import items, to_jsonable
from agent_workbench.application.service import AppService

router = APIRouter(prefix="/supervisors", tags=["supervisors"])


@router.get("")
async def list_supervisors(service: AppService = Depends(get_service)) -> dict:
    return items(service.list_supervisors())


@router.post("")
async def create_supervisor(payload: SupervisorPayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    values = dict(payload.values or {})
    if payload.model:
        values.setdefault("model_config_id", payload.model.get("id") or payload.model.get("model_config_id"))
    missing = [
        key for key in ("name", "model_config_id", "target_session_ids")
        if not values.get(key)
    ]
    if missing:
        # 缺必填字段属于请求错误，必须 400，不能把 TypeError 漏成 500。
        raise ValueError(f"缺少必填字段：{', '.join(missing)}")
    supervisor = service.create_supervisor(**values)
    log.write("audit", "supervisor_created", supervisor_id=(supervisor or {}).get("id") if isinstance(supervisor, dict) else None)
    return to_jsonable(supervisor)


@router.patch("/{supervisor_id}")
async def update_supervisor(supervisor_id: str, payload: SupervisorPayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    supervisor = service.update_supervisor(supervisor_id, **dict(payload.values or {}))
    log.write("audit", "supervisor_updated", supervisor_id=supervisor_id)
    return to_jsonable(supervisor)


@router.delete("/{supervisor_id}")
async def delete_supervisor(supervisor_id: str, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    service.delete_supervisor(supervisor_id)
    log.write("audit", "supervisor_deleted", level="warn", supervisor_id=supervisor_id)
    return {"ok": True}


@router.get("/{supervisor_id}/alerts")
async def supervisor_alerts(
    supervisor_id: str,
    limit: int = Query(default=100, ge=1, le=500),
    service: AppService = Depends(get_service),
) -> dict:
    return items(service.supervisor_alerts(supervisor_id, limit=limit))


@router.get("/{supervisor_id}/digest")
async def supervisor_digest(
    supervisor_id: str,
    target_session_id: str | None = Query(default=None),
    service: AppService = Depends(get_service),
) -> dict:
    return {"supervisor_id": supervisor_id, "digest": service.supervisor_digest(supervisor_id, target_session_id)}


@router.get("/alerts/all")
async def all_alerts(limit: int = Query(default=100, ge=1, le=500), service: AppService = Depends(get_service)) -> dict:
    return items(service.supervisor_alerts(None, limit=limit))


@router.get("/sessions/{session_id}/supervisor")
async def supervisor_for_session(session_id: str, service: AppService = Depends(get_service)) -> dict:
    return {"session_id": session_id, "supervisor": to_jsonable(service.supervisor_for_session(session_id)), "is_supervisor": service.is_supervisor_session(session_id)}


@router.post("/sessions/{session_id}/supervisor/question")
async def supervisor_question(session_id: str, payload: SupervisorQuestionPayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    service.send_supervisor_question(session_id, payload.question, payload.target_session_id)
    log.write("agent", "supervisor_question", session_id=session_id, target=payload.target_session_id)
    return {"ok": True}