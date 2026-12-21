"""Settings and harness endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from agent_workbench.api.deps import get_log, get_service
from agent_workbench.api.schemas import HarnessSettingPayload, SettingPayload
from agent_workbench.api.serializers import to_jsonable
from agent_workbench.application.service import AppService

router = APIRouter(tags=["settings"])

# Keys surfaced by the settings page; unknown keys are still readable so no
# backend capability is hidden from the new shell.
KNOWN_SETTINGS = (
    "theme", "language", "project_id", "max_concurrent_inference",
    "memory_auto_record", "web_home_mode", "codex_home_mode",
    "ui_scale", "sidebar_width", "inspector_width", "topology.layout",
)


@router.get("/settings")
async def get_settings(service: AppService = Depends(get_service)) -> dict:
    values: dict[str, Any] = {}
    for key in KNOWN_SETTINGS:
        values[key] = service.get_setting(key)
    return values


@router.get("/settings/{key}")
async def get_setting(key: str, service: AppService = Depends(get_service)) -> dict:
    return {"key": key, "value": service.get_setting(key)}


@router.put("/settings/{key}")
async def set_setting(key: str, payload: SettingPayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    service.set_setting(key, payload.value)
    log.write("audit", "setting_changed", key=key, value=payload.value)
    return {"ok": True, "key": key, "value": payload.value}


# ---- harness ------------------------------------------------------------
@router.get("/harness/budget/{scope_kind}/{scope_id}")
async def harness_budget(scope_kind: str, scope_id: str, service: AppService = Depends(get_service)) -> dict:
    return to_jsonable(service.harness_budget_summary(scope_kind, scope_id))


@router.get("/harness/usage/{scope_kind}/{scope_id}")
async def harness_usage(scope_kind: str, scope_id: str, service: AppService = Depends(get_service)) -> dict:
    return to_jsonable(service.harness_usage_by(scope_kind, scope_id))


@router.get("/harness/guard/events")
async def guard_events(
    session_id: str | None = None,
    turn_id: str | None = None,
    limit: int = Query(default=200, ge=1, le=500),
    service: AppService = Depends(get_service),
) -> dict:
    rows = service.harness_guard_events(session_id=session_id, turn_id=turn_id, limit=limit)
    return {"items": to_jsonable(rows), "total": len(rows)}


@router.get("/harness/guard/settings")
async def guard_settings(service: AppService = Depends(get_service)) -> dict:
    return to_jsonable(service.harness_guard_settings())


@router.patch("/harness/guard/settings")
async def update_guard_settings(payload: dict, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    result = service.update_harness_guard_settings(**payload)
    log.write("audit", "harness_guard_settings_updated", fields=sorted(payload))
    return to_jsonable(result)


@router.get("/harness/settings/{engine}")
async def harness_settings_get(engine: str, service: AppService = Depends(get_service)) -> dict:
    return to_jsonable(service.harness_settings_get(engine))


@router.put("/harness/settings/{engine}")
async def harness_settings_set(engine: str, payload: HarnessSettingPayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    service.harness_settings_set(engine, payload.key, payload.value)
    log.write("audit", "harness_settings_updated", engine=engine, key=payload.key)
    return {"ok": True}


@router.get("/harness/tools")
async def harness_tools(service: AppService = Depends(get_service)) -> dict:
    """Registered tools and sources; `executable` is per-row, never inferred."""
    return to_jsonable(service.harness_tool_capabilities())


@router.get("/harness/index/{session_id}")
async def harness_index(session_id: str, service: AppService = Depends(get_service)) -> dict:
    """Index coverage plus the live background-build state for a session."""
    return to_jsonable(service.harness_index_status(session_id))


# ---- context manager (Runtime 管理的上下文服务) --------------------------
def _context_manager(service: AppService):
    runtime = getattr(service, "runtime", None)
    manager = getattr(runtime, "context_manager", None)
    if manager is not None:
        return manager
    from agent_workbench.runtime.context_manager import ContextManager

    return ContextManager(service.repo)


@router.get("/harness/context-manager/settings")
async def context_manager_settings(service: AppService = Depends(get_service)) -> dict:
    manager = _context_manager(service)
    runtime = getattr(service, "runtime", None)
    payload = manager.get_settings().public_dict()
    if runtime is not None and hasattr(runtime, "metrics_snapshot"):
        payload["metrics"] = runtime.metrics_snapshot().get("compaction", {})
    return to_jsonable(payload)


@router.put("/harness/context-manager/settings")
async def update_context_manager_settings(
    payload: dict,
    service: AppService = Depends(get_service),
    log=Depends(get_log),
) -> dict:
    manager = _context_manager(service)
    try:
        updated = manager.update_settings(dict(payload or {}))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    log.write("audit", "context_manager_settings_updated", fields=sorted((payload or {}).keys()))
    return to_jsonable(updated)