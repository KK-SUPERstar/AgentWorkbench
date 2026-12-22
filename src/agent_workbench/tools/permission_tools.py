"""Structured permission request tool (Phase 1a).

Independent from report_intent(blocked/need_info): the latter stays a free-text
intent signal and is never parsed into a permission request.
"""

from __future__ import annotations

import json
from typing import Any

from pydantic_ai import RunContext

from agent_workbench.tools.context import SessionDeps


def _json(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


async def request_permission(
    ctx: RunContext[SessionDeps],
    permission: str,
    reason: str,
    scope: Any | None = None,
) -> str:
    """提交结构化权限申请（permission.requested），等待人类审批。

    Phase 1a 支持 write / terminal / dangerous；read 默认开启，不接受申请。
    请求里可带 scope 作为申请说明，但 Phase 1a 不生效（任何授权仍为全 workspace），
    仅留存到 permission_requests.scope_json 供 Phase 1b 审计。reason 必填。

    Args:
        permission: 申请权限：write | terminal | dangerous。
        reason: 为什么需要该权限（必填，进入审批队列与审计）。
        scope: 可选，期望的权限范围说明（Phase 1a 不生效，仅记录）。
    """
    deps = ctx.deps
    service = getattr(deps, "permission_service", None)
    if service is None:
        return _json({"status": "error", "error": "权限服务未接入当前运行时"})
    if not deps.permissions.get("read", False):
        return _json({"status": "denied", "error": "当前会话未开启 read 权限"})
    evidence: dict[str, Any] = {"source": "request_permission"}
    if getattr(deps, "turn_id", None):
        evidence["turn_id"] = deps.turn_id
    if getattr(deps, "group_id", None):
        evidence["group_id"] = deps.group_id
    try:
        result = service.request_permission(
            deps.session_id, permission, reason=reason, scope=scope,
            evidence=evidence, actor_source="agent",
        )
    except Exception as exc:  # noqa: BLE001
        return _json({"status": "error", "error": str(exc)})
    request = result.get("request") or {}
    return _json({
        "status": "ok",
        "tool": "request_permission",
        "request_id": request.get("id"),
        "request": request,
        "rule": result.get("rule"),
        "note": "申请已进入人工审批队列；未批准前不会获得权限。",
    })