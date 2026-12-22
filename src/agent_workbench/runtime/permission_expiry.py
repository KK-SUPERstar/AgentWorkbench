"""Shared lazy/watchdog expiry for permission requests (Phase 1a).

Request expiry is independent from grant expiry. Expiry is idempotent: only the
winner of ``pending|escalated -> expired`` emits ``permission.expired``.
"""

from __future__ import annotations

from typing import Any

from agent_workbench.domain.entities import utc_now


def expire_overdue_permission_requests(
    repo: Any, event_bus: Any, *, now: str | None = None,
) -> list[dict[str, Any]]:
    current = now or utc_now()
    expired: list[dict[str, Any]] = []
    try:
        overdue = repo.permissions.overdue_open_requests(current)
    except Exception:  # noqa: BLE001 - best-effort sweep must not crash callers
        return expired
    for item in overdue:
        request_id = str(item.get("id") or "")
        if not request_id:
            continue
        if not repo.permissions.mark_request_expired(request_id, now=current):
            continue
        payload = {
            "request_id": request_id,
            "requester_session_id": item.get("requester_session_id"),
            "permission": item.get("permission"),
            "reason": "expired",
            "expired_at": current,
        }
        if event_bus is not None:
            event_bus.emit(
                "permission.expired", item.get("requester_session_id"), **payload,
            )
        expired.append(payload)
    return expired