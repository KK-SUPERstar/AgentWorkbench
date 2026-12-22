"""FastAPI application factory for the AgentWorkbench backend process."""

from __future__ import annotations

import time
import uuid
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse

from agent_workbench.api.logging_setup import LogHub, span_var, trace_scope, trace_var
from agent_workbench.api.routers import accounts, agents, canvas, collab, conversations, groups, memory, models, permissions, sessions, settings, supervisors, system, tasks, ws
from agent_workbench.api.security import make_http_dependency
from agent_workbench.api.state import RuntimeState
from agent_workbench.codegraph.contracts import ProviderUnavailable

TRACE_HEADER = "x-trace-id"


def create_app(state: RuntimeState, web_dist: str | None = None) -> FastAPI:
    app = FastAPI(
        title="AgentWorkbench API",
        version=state.version,
        docs_url="/docs",
        openapi_url="/openapi.json",
    )
    app.state.rt = state
    log: LogHub = state.log

    @app.middleware("http")
    async def trace_middleware(request: Request, call_next):  # noqa: ANN001
        incoming = request.headers.get(TRACE_HEADER) or ""
        trace_id = incoming.strip() or f"tr_{uuid.uuid4().hex[:16]}"
        span_id = f"sp_{uuid.uuid4().hex[:8]}"
        started = time.perf_counter()
        token = trace_var.set(trace_id)
        span_token = span_var.set(span_id)
        state.last_trace_id = trace_id
        log.write(
            "comm", "request",
            method=request.method, path=request.url.path,
            query=str(request.url.query or ""),
            client=request.client.host if request.client else None,
        )
        try:
            response = await call_next(request)
        except Exception as exc:  # noqa: BLE001
            duration = round((time.perf_counter() - started) * 1000, 2)
            log.write(
                "comm", "request_error", level="error",
                method=request.method, path=request.url.path,
                duration_ms=duration, error=f"{type(exc).__name__}: {exc}",
            )
            log.write(
                "crash", "request_crash", level="error",
                method=request.method, path=request.url.path,
                error=f"{type(exc).__name__}: {exc}",
                last_position=f"{request.method} {request.url.path}",
            )
            trace_var.reset(token)
            span_var.reset(span_token)
            return JSONResponse(
                status_code=500,
                content={"error": {"code": "internal_error", "message": str(exc), "trace_id": trace_id}},
                headers={TRACE_HEADER: trace_id},
            )
        duration = round((time.perf_counter() - started) * 1000, 2)
        log.write(
            "comm", "response" if response.status_code < 400 else "response_error",
            level="info" if response.status_code < 400 else "warn",
            method=request.method, path=request.url.path, status=response.status_code,
            duration_ms=duration, client=request.client.host if request.client else None,
        )
        response.headers[TRACE_HEADER] = trace_id
        parts = [part for part in request.url.path.split("/") if part]
        if "sessions" in parts:
            index = parts.index("sessions")
            if len(parts) > index + 1:
                state.remember_trace(parts[index + 1], trace_id)
        trace_var.reset(token)
        span_var.reset(span_token)
        return response

    def _error(status: int, code: str, exc: Exception) -> JSONResponse:
        trace_id = trace_var.get()
        log.write("comm", "error", level="warn", code=code, status=status, message=str(exc))
        return JSONResponse(
            status_code=status,
            content={"error": {"code": code, "message": str(exc), "trace_id": trace_id}},
            headers={TRACE_HEADER: trace_id or ""},
        )

    @app.exception_handler(KeyError)
    async def key_error_handler(_request: Request, exc: KeyError) -> JSONResponse:
        return _error(404, "not_found", exc)

    @app.exception_handler(ValueError)
    async def value_error_handler(_request: Request, exc: ValueError) -> JSONResponse:
        return _error(400, "invalid_request", exc)

    @app.exception_handler(PermissionError)
    async def permission_error_handler(_request: Request, exc: PermissionError) -> JSONResponse:
        return _error(403, "forbidden", exc)

    @app.exception_handler(ProviderUnavailable)
    async def provider_unavailable_handler(_request: Request, exc: ProviderUnavailable) -> JSONResponse:
        # 外部提供方（如 CGC）未安装/不可用是"依赖缺失"，必须 503，
        # 否则前端无法区分"环境没装"与"后端 bug"。
        return _error(503, "provider_unavailable", exc)

    guard = [Depends(make_http_dependency(state.token))]
    for module in (system, models, agents, accounts, sessions, permissions, collab, groups, tasks, supervisors, memory, settings, conversations, canvas):
        app.include_router(module.router, dependencies=guard)
    app.include_router(ws.router)

    @app.get("/")
    async def root() -> dict[str, Any]:
        return {"name": "AgentWorkbench API", "version": state.version, "docs": "/docs", "ws": "/events"}

    if web_dist:
        from agent_workbench.api.webboot import install_web_ui

        install_web_ui(app, state, web_dist)

    return app