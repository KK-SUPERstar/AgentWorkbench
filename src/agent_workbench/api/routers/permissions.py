"""Permission requests, human approval queue, grants and revoke (Phase 1a)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from agent_workbench.api.deps import get_log, get_service
from agent_workbench.api.schemas import (
    PermissionDecisionPayload,
    PermissionEscalatePayload,
    PermissionRequestPayload,
    PermissionRevokePayload,
)
from agent_workbench.api.serializers import items, to_jsonable
from agent_workbench.application.service import AppService

router = APIRouter(tags=["permissions"])


@router.post("/permissions/requests")
async def create_permission_request(
    payload: PermissionRequestPayload,
    service: AppService = Depends(get_service),
    log=Depends(get_log),
) -> dict:
    result = service.services.permissions.request_permission(
        payload.requester_session_id, payload.permission,
        reason=payload.reason, scope=payload.scope, evidence=payload.evidence or {},
        actor_source="agent",
    )
    log.write(
        "audit", "permission_requested", level="warn",
        session_id=payload.requester_session_id, permission=payload.permission,
        request_id=(result.get("request") or {}).get("id"),
    )
    return to_jsonable(result)


@router.get("/permissions/requests")
async def list_permission_requests(
    status: str = Query(default="", description="comma-separated status filter"),
    service: AppService = Depends(get_service),
) -> dict:
    statuses = [s.strip() for s in status.split(",") if s.strip()] or None
    return items(service.services.permissions.list_requests(statuses))


@router.post("/permissions/requests/{request_id}/approve")
async def approve_permission_request(
    request_id: str,
    payload: PermissionDecisionPayload,
    service: AppService = Depends(get_service),
    log=Depends(get_log),
) -> dict:
    result = service.services.permissions.approve_request(
        request_id, decided_by="user", reason=payload.reason,
    )
    log.write(
        "audit", "permission_approved", level="warn", request_id=request_id,
        grant_id=result.get("grant_id"),
    )
    return to_jsonable(result)


@router.post("/permissions/requests/{request_id}/deny")
async def deny_permission_request(
    request_id: str,
    payload: PermissionDecisionPayload,
    service: AppService = Depends(get_service),
    log=Depends(get_log),
) -> dict:
    result = service.services.permissions.deny_request(
        request_id, decided_by="user", reason=payload.reason,
    )
    log.write("audit", "permission_denied", level="warn", request_id=request_id)
    return to_jsonable(result)


@router.post("/permissions/requests/{request_id}/escalate")
async def escalate_permission_request(
    request_id: str,
    payload: PermissionEscalatePayload,
    service: AppService = Depends(get_service),
    log=Depends(get_log),
) -> dict:
    result = service.services.permissions.escalate_request(
        request_id, decided_by="user", reason=payload.reason,
    )
    log.write("audit", "permission_escalated", level="warn", request_id=request_id)
    return to_jsonable(result)


@router.get("/permissions/grants")
async def list_permission_grants(
    session_id: str | None = Query(default=None),
    service: AppService = Depends(get_service),
) -> dict:
    return items(service.services.permissions.list_grants(session_id))


@router.post("/permissions/grants/{grant_id}/revoke")
async def revoke_permission_grant(
    grant_id: str,
    payload: PermissionRevokePayload | None = None,
    service: AppService = Depends(get_service),
    log=Depends(get_log),
) -> dict:
    result = service.services.permissions.revoke_grant(
        grant_id, actor="user", reason=(payload.reason if payload else ""),
    )
    log.write(
        "audit", "permission_revoked", level="warn", grant_id=grant_id,
        status=result.get("status"),
    )
    return to_jsonable(result)