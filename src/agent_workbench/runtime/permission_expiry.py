"""Shared lazy/watchdog expiry for permission requests and grants (Phase 1b).

Request expiry is independent from grant expiry. Request expiry is idempotent:
only the winner of ``pending|escalated -> expired`` emits ``permission.expired``.
Grant expiry is computed from ``permission_grants.expires_at`` on every access
decision; the sweep below only synchronizes the legacy session boolean flag.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from agent_workbench.domain.entities import utc_now
from agent_workbench.runtime.permission_scope import grant_is_active, parse_time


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


def expire_overdue_permission_grants(
    repo: Any, *, now: str | None = None,
) -> list[dict[str, Any]]:
    """Clear session boolean flags when all grants for a permission have expired.

    Actual access enforcement never trusts the boolean alone: tools call
    ``resolve_permission_decision`` which excludes expired grants. This sweep
    keeps UI/registry state consistent without a schema marker on grants.
    """
    current = now or utc_now()
    current_dt = parse_time(current)
    if current_dt is None:
        return []
    if current_dt.tzinfo is None:
        current_dt = current_dt.replace(tzinfo=timezone.utc)
    expired: list[dict[str, Any]] = []
    try:
        grants = repo.permissions.list_grants()
    except Exception:  # noqa: BLE001
        return expired
    by_session: dict[str, list[dict[str, Any]]] = {}
    for grant in grants:
        by_session.setdefault(str(grant.get("session_id") or ""), []).append(grant)
    for session_id, rows in by_session.items():
        if not session_id:
            continue
        session = repo.sessions.get(session_id)
        if session is None:
            continue
        perms = dict(session.permissions or {})
        changed = False
        for permission in {str(row.get("permission") or "") for row in rows}:
            if not permission:
                continue
            related = [row for row in rows if row.get("permission") == permission]
            if any(grant_is_active(row, now=current) for row in related):
                continue
            overdue = [
                row for row in related
                if not row.get("revoked_at")
                and (expires := parse_time(row.get("expires_at"))) is not None
                and expires <= current_dt
            ]
            if not overdue:
                continue
            if bool(perms.get(permission, False)):
                perms[permission] = False
                changed = True
                expired.append({
                    "grant_id": overdue[-1].get("id"),
                    "session_id": session_id,
                    "permission": permission,
                    "reason": "expired",
                    "expired_at": current,
                })
        if changed:
            session.permissions = perms
            repo.sessions.update(session)
    return expired