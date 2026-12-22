"""Permission request/approval domain service (Phase 1a, Migration 37).

Phase 1a deliberately has no scope enforcement: every new grant is full-workspace
and ``risk_tier=high``. The tables/events already reserve ``scope`` for Phase 1b.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from agent_workbench.application.service_base import ServiceBase
from agent_workbench.domain.enums import DEFAULT_PERMISSIONS
from agent_workbench.runtime.permission_expiry import expire_overdue_permission_requests
from agent_workbench.utils.ids import new_id

REQUEST_TTL_HOURS = 24
HIGH_RISK_PERMISSIONS = frozenset({"write", "terminal", "dangerous"})


def classify_permission_request(permission: str, scope: Any = None) -> dict[str, Any]:
    """Phase 1a rule engine: no scope model => every new grant is high risk."""
    if permission == "read":
        raise ValueError("read 权限默认开启，无需申请")
    if permission not in DEFAULT_PERMISSIONS:
        raise ValueError(f"未知权限：{permission}")
    if permission not in HIGH_RISK_PERMISSIONS:
        raise ValueError(f"该权限不支持申请：{permission}")
    return {
        "risk_tier": "high",
        "requires_human": True,
        "approver_kind": "human",
        "reason": "Phase 1a 无 scope 模型：任何授权均为全 workspace 全量授权，按高风险强制人工审批",
    }


class PermissionService(ServiceBase):
    """Owns permission.requested -> approve/deny/escalate/expire/revoke."""

    domain = "permissions"

    def _expire_due(self, now: str | None = None) -> list[dict[str, Any]]:
        return expire_overdue_permission_requests(self.repo, self.event_bus, now=now)

    def approval_policy(self) -> str:
        try:
            value = self.repo.settings.get("permission_approval_policy", "human_only")
        except Exception:  # noqa: BLE001
            value = "human_only"
        return str(value or "human_only").strip() or "human_only"

    # ---- requests ---------------------------------------------------------
    def request_permission(
        self,
        requester_session_id: str,
        permission: str,
        *,
        reason: str,
        scope: Any = None,
        evidence: dict[str, Any] | None = None,
        actor_source: str = "agent",
        now: str | None = None,
    ) -> dict[str, Any]:
        session = self.repo.sessions.get(requester_session_id)
        if session is None:
            raise KeyError("申请会话不存在")
        clean_reason = str(reason or "").strip()
        if not clean_reason:
            raise ValueError("申请权限必须提供非空 reason")
        rule = classify_permission_request(permission, scope)
        base_now = now or datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        expires_at = (
            datetime.fromisoformat(base_now.replace("Z", "+00:00")) + timedelta(hours=REQUEST_TTL_HOURS)
        ).isoformat(timespec="milliseconds")
        clean_evidence = dict(evidence or {})
        clean_evidence.setdefault("actor_source", actor_source)
        request = self.repo.permissions.create_request(
            requester_session_id=requester_session_id, permission=permission,
            reason=clean_reason, scope=scope, risk_tier=rule["risk_tier"],
            evidence=clean_evidence, expires_at=expires_at,
        )
        if self.event_bus is not None:
            self.event_bus.emit(
                "permission.requested", requester_session_id,
                request_id=request["id"],
                requester_session_id=requester_session_id,
                permission=permission, scope=scope, risk_tier=rule["risk_tier"],
                reason=clean_reason, evidence=clean_evidence,
                requires_human=True, approval_policy=self.approval_policy(),
                expires_at=expires_at,
            )
        return {"request": request, "rule": rule}

    def list_requests(
        self, statuses: list[str] | None = None, *, now: str | None = None,
    ) -> list[dict[str, Any]]:
        self._expire_due(now)
        return self.repo.permissions.list_requests(statuses)

    def get_request(self, request_id: str, *, now: str | None = None) -> dict[str, Any]:
        self._expire_due(now)
        row = self.repo.permissions.get_request(request_id)
        if row is None:
            raise KeyError("权限申请不存在")
        return row

    # ---- decisions --------------------------------------------------------
    def approve_request(
        self, request_id: str, *, decided_by: str = "user", reason: str = "",
        decided_by_session_id: str | None = None, approval_policy: str | None = None,
        now: str | None = None,
    ) -> dict[str, Any]:
        row = self.get_request(request_id, now=now)
        if row["status"] not in ("pending", "escalated"):
            raise ValueError(f"申请状态不可批准：{row['status']}")
        if decided_by_session_id and decided_by_session_id == row["requester_session_id"]:
            raise PermissionError("申请者不能审批自己的权限申请（自批拒绝）")
        # Phase 1a 规则引擎：所有新申请都是 high risk，强制人工；agent_reviewer 不生效。
        policy = approval_policy or self.approval_policy()
        if policy != "human_only" and decided_by != "user":
            raise PermissionError("高风险权限申请强制人工审批，agent_reviewer/auto 不生效")
        # 批准不扩大：permission 原样复制；Phase 1a 授予全 workspace，scope 不生效。
        permission = row["permission"]
        current = now or datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        grant = self.repo.permissions.create_grant(
            session_id=row["requester_session_id"], permission=permission,
            granted_by=decided_by, reason=reason or row.get("reason"),
            scope=None, risk_tier=str(row.get("risk_tier") or "high"),
            legacy_broad_grant=False, source_request_id=request_id,
            approver_session_id=decided_by_session_id,
        )
        if not self.repo.permissions.mark_request_granted(
            request_id, grant_id=grant["id"], decided_by=decided_by,
            decided_by_session_id=decided_by_session_id,
            reason=reason or "", now=current,
        ):
            # CAS 失败（并发审批/驳回/过期已先改状态）：撤回刚创建的 grant，避免孤儿授权。
            self.repo.permissions.delete_grant(grant["id"])
            raise ValueError("申请状态已变化，批准失败")
        event_id = new_id("evt")
        if self.event_bus is not None:
            self.event_bus.emit(
                "permission.granted", row["requester_session_id"],
                event_id=event_id, grant_id=grant["id"], grant_event_id=event_id,
                request_id=request_id, requester_session_id=row["requester_session_id"],
                permission=permission, scope=None, risk_tier=grant.get("risk_tier"),
                legacy_broad_grant=False, granted_by=decided_by, reason=reason or "",
                approver_session_id=decided_by_session_id,
            )
        self.repo.permissions.set_grant_event(grant["id"], event_id)
        session = self.repo.sessions.get(row["requester_session_id"])
        if session is not None:
            perms = dict(session.permissions or {})
            perms[permission] = True
            session.permissions = perms
            self.repo.sessions.update(session)
        return {
            "status": "granted", "request": self.repo.permissions.get_request(request_id),
            "grant": self.repo.permissions.get_grant(grant["id"]), "grant_id": grant["id"],
            "grant_event_id": event_id,
        }

    def deny_request(
        self, request_id: str, *, decided_by: str = "user", reason: str = "",
        decided_by_session_id: str | None = None, now: str | None = None,
    ) -> dict[str, Any]:
        row = self.get_request(request_id, now=now)
        if row["status"] not in ("pending", "escalated"):
            raise ValueError(f"申请状态不可驳回：{row['status']}")
        current = now or datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        if not self.repo.permissions.mark_request_denied(
            request_id, decided_by=decided_by, decided_by_session_id=decided_by_session_id,
            reason=reason or "", now=current,
        ):
            raise ValueError("申请状态已变化，驳回失败")
        if self.event_bus is not None:
            self.event_bus.emit(
                "permission.denied", row["requester_session_id"],
                request_id=request_id, requester_session_id=row["requester_session_id"],
                permission=row["permission"], reason=reason or "",
                decided_by=decided_by, approver_session_id=decided_by_session_id,
            )
        return {"status": "denied", "request": self.repo.permissions.get_request(request_id)}

    def escalate_request(
        self, request_id: str, *, decided_by: str = "user", reason: str = "",
        decided_by_session_id: str | None = None, now: str | None = None,
    ) -> dict[str, Any]:
        clean_reason = str(reason or "").strip()
        if not clean_reason:
            raise ValueError("escalate 必须提供非空 reason")
        row = self.get_request(request_id, now=now)
        if row["status"] == "escalated":
            return {"status": "escalated", "already_escalated": True, "request": row}
        if row["status"] != "pending":
            raise ValueError(f"申请状态不可升级：{row['status']}")
        if not self.repo.permissions.mark_request_escalated(request_id, reason=clean_reason):
            raise ValueError("申请状态已变化，升级失败")
        if self.event_bus is not None:
            self.event_bus.emit(
                "permission.escalated", row["requester_session_id"],
                request_id=request_id, requester_session_id=row["requester_session_id"],
                permission=row["permission"], reason=clean_reason,
                decided_by=decided_by, approver_session_id=decided_by_session_id,
            )
        return {"status": "escalated", "request": self.repo.permissions.get_request(request_id)}

    # ---- grants -----------------------------------------------------------
    def list_grants(self, session_id: str | None = None) -> list[dict[str, Any]]:
        return self.repo.permissions.list_grants(session_id)

    def revoke_grant(
        self, grant_id: str, *, actor: str = "user", reason: str = "",
    ) -> dict[str, Any]:
        if actor != "user":
            raise PermissionError("Phase 1a 仅允许人类撤销授权")
        grant = self.repo.permissions.get_grant(grant_id)
        if grant is None:
            raise KeyError("授权不存在")
        if grant.get("revoked_at"):
            return {"status": "already_revoked", "grant": grant}
        if not self.repo.permissions.revoke_grant(grant_id):
            return {"status": "already_revoked", "grant": self.repo.permissions.get_grant(grant_id)}
        if self.event_bus is not None:
            self.event_bus.emit(
                "permission.revoked", grant["session_id"],
                grant_id=grant_id, permission=grant["permission"],
                actor=actor, reason=reason or "",
            )
        session = self.repo.sessions.get(grant["session_id"])
        if session is not None:
            still_active = any(
                g["permission"] == grant["permission"] and not g.get("revoked_at")
                for g in self.repo.permissions.list_grants(grant["session_id"])
            )
            if not still_active:
                perms = dict(session.permissions or {})
                perms[grant["permission"]] = False
                session.permissions = perms
                self.repo.sessions.update(session)
        return {"status": "revoked", "grant": self.repo.permissions.get_grant(grant_id)}

    def sweep_expired_requests(self, *, now: str | None = None) -> list[dict[str, Any]]:
        return self._expire_due(now)