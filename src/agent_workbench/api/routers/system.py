"""System, lifecycle and log endpoints."""

from __future__ import annotations

import os

from fastapi import APIRouter, Depends, Query

from agent_workbench.api.deps import get_log, get_state
from agent_workbench.api.serializers import to_jsonable
from agent_workbench.api.state import RuntimeState
from agent_workbench.api.webboot import browse_dirs, browse_roots

router = APIRouter(prefix="/system", tags=["system"])


@router.get("/health")
async def health(state: RuntimeState = Depends(get_state)) -> dict:
    status = "ready" if state.ready and not state.shutting_down else ("shutting_down" if state.shutting_down else "starting")
    return {"status": status, **state.info()}


@router.get("/info")
async def info(state: RuntimeState = Depends(get_state)) -> dict:
    return state.info()


@router.post("/heartbeat")
async def heartbeat(state: RuntimeState = Depends(get_state), log=Depends(get_log)) -> dict:
    log.write("process", "heartbeat", pid=os.getpid(), uptime_ms=state.uptime_ms())
    return {"ok": True, "backend_pid": os.getpid(), "uptime_ms": state.uptime_ms()}


@router.post("/shutdown")
async def shutdown(state: RuntimeState = Depends(get_state)) -> dict:
    log = state.log
    if state.shutting_down:
        return {"ok": True, "already": True}
    state.shutting_down = True
    log.write("process", "shutdown_requested", pid=os.getpid())
    state.shutdown_event.set()
    return {"ok": True}


@router.get("/logs/{category}")
async def tail_logs(
    category: str,
    limit: int = Query(default=200, ge=1, le=5000),
    log=Depends(get_log),
) -> dict:
    rows = log.tail(category, limit=limit)
    return {"category": category, "items": to_jsonable(rows), "total": len(rows)}


@router.get("/logs/trace/{trace_id}")
async def trace_logs(trace_id: str, limit: int = Query(default=200, ge=1, le=5000), log=Depends(get_log)) -> dict:
    grouped = log.by_trace(trace_id, limit_per_category=limit)
    merged = [row for rows in grouped.values() for row in rows]
    merged.sort(key=lambda row: str(row.get("ts") or ""))
    return {"trace_id": trace_id, "items": to_jsonable(merged), "total": len(merged), "by_category": {k: len(v) for k, v in grouped.items()}}


@router.get("/crash")
async def crash_summary(log=Depends(get_log)) -> dict:
    rows = log.tail("crash", limit=50)
    return {"items": to_jsonable(rows), "total": len(rows)}


@router.get("/stats")
async def stats(state: RuntimeState = Depends(get_state)) -> dict:
    service = state.service
    return {
        "sessions": len(service.list_sessions(include_archived=True)),
        "tasks": len(service.list_tasks()),
        "ws_clients": state.hub.client_count,
        "ws_backlog": state.hub.backlog,
        "ws_dropped": state.hub.dropped,
    }


@router.get("/metrics")
async def metrics(state: RuntimeState = Depends(get_state)) -> dict:
    """P0-2：运行时关键指标（队列深度 / semaphore 等待 / 投递积压 / watchdog）。"""
    runtime = getattr(state.service, "runtime", None)
    if runtime is not None and hasattr(runtime, "metrics_snapshot"):
        return runtime.metrics_snapshot()
    from agent_workbench.tools.registry import tool_metrics_snapshot

    return {"available": False, "tool_metrics": tool_metrics_snapshot()}


@router.get("/fs/roots")
async def fs_roots() -> dict:
    """Read-only roots for the local workspace picker (no file contents)."""
    return {"items": browse_roots()}


@router.get("/fs/dirs")
async def fs_dirs(path: str = Query(default="")) -> dict:
    """List child directories only; rejects relative, UNC and device paths."""
    return browse_dirs(path)