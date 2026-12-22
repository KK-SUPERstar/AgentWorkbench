"""Phase 1a permission request/approval tests (Migration 37)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from agent_workbench.api.schemas import PermissionDecisionPayload
from agent_workbench.application.services.permissions import PermissionService
from agent_workbench.domain.entities import ModelConfig, Session
from agent_workbench.runtime.events import EventBus
from agent_workbench.storage.database import Database
from agent_workbench.storage.migrations import MIGRATIONS, apply_migrations
from agent_workbench.storage.repositories import Repository
from agent_workbench.tools.context import SessionDeps
from agent_workbench.tools.permission_tools import request_permission
from agent_workbench.tools.registry import build_default_registry


def _setup(tmp_path: Path):
    db = Database(tmp_path / "perm.db")
    result = apply_migrations(db)
    assert 37 in result.applied
    repo = Repository(db)
    model = repo.models.create(ModelConfig(
        id="m1", display_name="T", provider="deepseek",
        base_url="https://api.deepseek.com", model_id="deepseek-chat", context_limit=8000,
    ))
    for sid in ("s_producer", "s_other"):
        repo.sessions.create(Session(
            id=sid, name=sid, model_config_id=model.id, model_snapshot=model.snapshot(),
            workspace_path=str(tmp_path), permissions={"read": True, "write": False, "terminal": False},
        ))
    events: list = []
    bus = EventBus()
    bus.subscribe(events.append)
    svc = PermissionService(repo=repo, event_bus=bus)
    return repo, svc, events, tmp_path


def _kinds(events: list) -> list[str]:
    return [e.kind for e in events]


def test_migration_37_new_schema_and_legacy_grant_backfill(tmp_path: Path):
    db = Database(tmp_path / "m37.db")
    with db.transaction() as conn:
        for version, script in sorted(MIGRATIONS, key=lambda item: item[0]):
            if version > 36:
                break
            conn.executescript(script)
            conn.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (?, datetime('now'))",
                (version,),
            )
    repo = Repository(db)
    model = repo.models.create(ModelConfig(
        id="m1", display_name="T", provider="deepseek",
        base_url="https://api.deepseek.com", model_id="deepseek-chat", context_limit=8000,
    ))
    repo.sessions.create(Session(
        id="s_legacy", name="legacy", model_config_id=model.id, model_snapshot=model.snapshot(),
        workspace_path=str(tmp_path), permissions={"read": True, "write": True},
    ))
    db.execute(
        "INSERT INTO permission_grants(id, session_id, permission, granted_by, reason, granted_at) "
        "VALUES ('perm_old','s_legacy','write','user','old','2026-01-01T00:00:00+00:00')"
    )
    old_id = "perm_old"
    result = apply_migrations(db)
    assert 37 in result.applied
    grant = repo.permissions.get_grant(old_id)
    assert grant["scope"] is None
    assert grant["legacy_broad_grant"] is True
    assert grant["risk_tier"] == "high"
    assert grant["approver_session_id"] is None
    assert grant["granted_by"] == "user"
    # read 已是默认，不需要申请；新授权不再是 legacy
    new_grant = repo.permissions.create_grant(
        session_id="s_legacy", permission="terminal", granted_by="user", reason="new",
    )
    assert new_grant["legacy_broad_grant"] is False


@pytest.mark.asyncio
async def test_request_permission_tool_creates_structured_request_and_event(tmp_path: Path):
    repo, svc, events, _ = _setup(tmp_path)
    deps = SessionDeps(
        session_id="s_producer", session_name="p", workspace_root=tmp_path,
        permissions={"read": True, "write": False}, attachments_dir=tmp_path / "a",
        permission_service=svc, turn_id="turn_1",
    )
    out = json.loads(await request_permission(
        SimpleNamespace(deps=deps), "write", "需要写设计文档",
        scope={"workspace_path": str(tmp_path), "paths": ["docs/design/**"]},
    ))
    assert out["status"] == "ok" and out["request_id"]
    req = repo.permissions.get_request(out["request_id"])
    assert req["status"] == "pending" and req["risk_tier"] == "high"
    assert req["scope"] == {"workspace_path": str(tmp_path), "paths": ["docs/design/**"]}
    assert req["evidence"]["turn_id"] == "turn_1"
    assert events[-1].kind == "permission.requested"
    assert events[-1].data["request_id"] == req["id"]
    # 不桥接 report_intent，也不自动授权
    assert repo.permissions.list_grants("s_producer") == []
    assert repo.sessions.get("s_producer").permissions["write"] is False


@pytest.mark.asyncio
async def test_read_request_rejected_without_request_row(tmp_path: Path):
    repo, svc, events, _ = _setup(tmp_path)
    deps = SessionDeps(
        session_id="s_producer", session_name="p", workspace_root=tmp_path,
        permissions={"read": True}, attachments_dir=tmp_path / "a", permission_service=svc,
    )
    out = json.loads(await request_permission(SimpleNamespace(deps=deps), "read", "想读文件"))
    assert out["status"] == "error" and "无需申请" in out["error"]
    assert repo.permissions.list_requests() == [] and events == []


def test_self_approval_rejected_and_high_risk_forced_human(tmp_path: Path):
    repo, svc, events, _ = _setup(tmp_path)
    req = svc.request_permission("s_producer", "terminal", reason="跑测试")["request"]
    with pytest.raises(PermissionError, match="自批拒绝"):
        svc.approve_request(req["id"], decided_by="agent", decided_by_session_id="s_producer")
    assert repo.permissions.get_request(req["id"])["status"] == "pending"
    # 即使配置 agent_reviewer，高风险仍强制人工（agent 无入口）
    repo.settings.set("permission_approval_policy", "agent_reviewer")
    with pytest.raises(PermissionError, match="强制人工"):
        svc.approve_request(req["id"], decided_by="agent", decided_by_session_id="s_other")
    assert repo.permissions.list_grants("s_producer") == []
    # 人类审批仍可用
    approved = svc.approve_request(req["id"], decided_by="user", reason="同意")
    assert approved["status"] == "granted"


def test_approve_schema_forbids_permission_or_scope_override(tmp_path: Path):
    with pytest.raises(ValidationError):
        PermissionDecisionPayload(reason="ok", permission="terminal")
    with pytest.raises(ValidationError):
        PermissionDecisionPayload(reason="ok", scope={"paths": ["**"]})
    app = FastAPI()
    app.state.rt = SimpleNamespace(service=SimpleNamespace(), log=SimpleNamespace(write=lambda *a, **k: None))
    from agent_workbench.api.routers import permissions as perm_router

    app.include_router(perm_router.router)
    client = TestClient(app)
    # 路由内部即使被调用也不应执行；extra=forbid 在进入 handler 前返回 422
    resp = client.post("/permissions/requests/preq_x/approve", json={"reason": "ok", "permission": "terminal"})
    assert resp.status_code == 422
    resp2 = client.post("/permissions/requests/preq_x/escalate", json={})
    assert resp2.status_code == 422


def test_approve_copies_request_exactly_and_scope_is_copied_for_phase1b(tmp_path: Path):
    repo, svc, events, _ = _setup(tmp_path)
    req = svc.request_permission(
        "s_producer", "write", reason="写文档", scope={"paths": ["docs/**"]},
    )["request"]
    res = svc.approve_request(req["id"], decided_by="user", reason="批准")
    grant = repo.permissions.get_grant(res["grant_id"])
    assert grant["permission"] == "write"  # 不会变成 terminal
    assert grant["scope"] == {"paths": ["docs/**"]} and grant["legacy_broad_grant"] is False
    assert grant["source_request_id"] == req["id"]
    # 人工审批：granted_by 标识人类入口，approver_session_id 留空供 Phase 2 agent 审批区分。
    assert grant["granted_by"] == "user"
    assert grant["approver_session_id"] is None
    assert res["request"]["decided_by_session_id"] is None
    assert res["request"]["scope"] == {"paths": ["docs/**"]}
    assert "permission.granted" in _kinds(events)
    granted_ev = [e for e in events if e.kind == "permission.granted"][-1]
    assert granted_ev.data["grant_id"] == grant["id"]
    assert granted_ev.data["grant_event_id"] == grant["grant_event_id"]
    assert granted_ev.data["scope"] == {"paths": ["docs/**"]}
    assert repo.sessions.get("s_producer").permissions["write"] is True


def test_deny_and_escalate_state_placeholder_events(tmp_path: Path):
    repo, svc, events, _ = _setup(tmp_path)
    r1 = svc.request_permission("s_producer", "write", reason="a")["request"]
    denied = svc.deny_request(r1["id"], decided_by="user", reason="不需要")
    assert denied["status"] == "denied"
    assert "permission.denied" in _kinds(events)
    assert repo.permissions.list_grants("s_producer") == []

    r2 = svc.request_permission("s_producer", "terminal", reason="b")["request"]
    with pytest.raises(ValueError, match="escalate 必须提供非空 reason"):
        svc.escalate_request(r2["id"], reason="")
    esc = svc.escalate_request(r2["id"], decided_by="user", reason="需要人工复核")
    assert esc["status"] == "escalated" and esc["request"]["status"] == "escalated"
    again = svc.escalate_request(r2["id"], decided_by="user", reason="再来一次")
    assert again["already_escalated"] is True
    assert _kinds(events).count("permission.escalated") == 1
    assert [r["id"] for r in svc.list_requests(["pending", "escalated"])] == [r2["id"]]


def test_lazy_expire_is_idempotent_and_blocks_approval(tmp_path: Path):
    repo, svc, events, _ = _setup(tmp_path)
    created = svc.request_permission(
        "s_producer", "write", reason="expire me", now="2026-01-01T00:00:00.000+00:00",
    )["request"]
    assert created["status"] == "pending"
    later = "2026-01-02T00:00:01.000+00:00"
    rows = svc.list_requests(["pending", "escalated"], now=later)
    assert rows == []
    expired = repo.permissions.get_request(created["id"])
    assert expired["status"] == "expired"
    assert _kinds(events).count("permission.expired") == 1
    svc.list_requests(["pending", "escalated"], now=later)
    assert _kinds(events).count("permission.expired") == 1  # 幂等
    with pytest.raises(ValueError, match="不可批准"):
        svc.approve_request(created["id"], now=later)


def test_watchdog_expiry_sweep_helper_is_idempotent(tmp_path: Path):
    from agent_workbench.runtime.permission_expiry import expire_overdue_permission_requests

    repo, svc, events, _ = _setup(tmp_path)
    req = svc.request_permission(
        "s_producer", "write", reason="watchdog", now="2026-01-01T00:00:00.000+00:00",
    )["request"]
    later = "2026-01-02T00:00:01.000+00:00"
    first = expire_overdue_permission_requests(repo, svc.event_bus, now=later)
    assert [item["request_id"] for item in first] == [req["id"]]
    assert repo.permissions.get_request(req["id"])["status"] == "expired"
    second = expire_overdue_permission_requests(repo, svc.event_bus, now=later)
    assert second == []
    assert _kinds(events).count("permission.expired") == 1


def test_revoke_by_grant_id_is_idempotent_and_immediate(tmp_path: Path):
    repo, svc, events, _ = _setup(tmp_path)
    req = svc.request_permission("s_producer", "terminal", reason="x")["request"]
    res = svc.approve_request(req["id"], decided_by="user")
    grant_id = res["grant_id"]
    first = svc.revoke_grant(grant_id, actor="user", reason="不再需要")
    assert first["status"] == "revoked" and first["grant"]["revoked_at"]
    assert _kinds(events).count("permission.revoked") == 1
    assert repo.sessions.get("s_producer").permissions["terminal"] is False
    second = svc.revoke_grant(grant_id, actor="user")
    assert second["status"] == "already_revoked"
    assert _kinds(events).count("permission.revoked") == 1
    with pytest.raises(PermissionError):
        svc.revoke_grant(grant_id, actor="agent")


def test_request_permission_tool_registration_and_verifier_exclusion(tmp_path: Path):
    registry = build_default_registry()
    session = Session(
        id="s1", name="s1", model_config_id="m1", model_snapshot={},
        permissions={"read": True}, tool_policy={},
    )
    names = {s.name for s in registry.for_session(
        session=session, workspace=tmp_path, collaboration_mode=None,
    )}
    assert "request_permission" in names
    verifier_names = {s.name for s in registry.for_session(
        session=session, workspace=tmp_path, collaboration_mode=None, verifier_mode=True,
    )}
    assert "request_permission" not in verifier_names
    spec = registry.get("request_permission")
    assert spec.permission == "read"


def test_approve_atomic_cas_loser_writes_no_grant(tmp_path: Path):
    repo, svc, events, _ = _setup(tmp_path)
    req = svc.request_permission("s_producer", "terminal", reason="race")["request"]
    first = repo.permissions.approve_request_atomic(
        req["id"], session_id="s_producer", permission="terminal", granted_by="user",
        grant_reason="ok", decided_by="user", decided_by_session_id=None,
        decision_reason="ok", risk_tier="high", now="2026-01-01T00:00:00+00:00",
    )
    assert first is not None
    second = repo.permissions.approve_request_atomic(
        req["id"], session_id="s_producer", permission="terminal", granted_by="user",
        grant_reason="late", decided_by="user", decided_by_session_id=None,
        decision_reason="late", risk_tier="high", now="2026-01-01T00:00:01+00:00",
    )
    assert second is None
    assert [g["id"] for g in repo.permissions.list_grants("s_producer")] == [first["id"]]
    assert repo.permissions.get_request(req["id"])["grant_id"] == first["id"]


def test_database_execute_returns_lastrowid_and_execute_count_returns_rowcount(tmp_path: Path):
    db = Database(tmp_path / "semantics.db")
    apply_migrations(db)
    rowid = db.execute(
        "INSERT INTO settings(key, value) VALUES ('k_semantics', 'v')"
    )
    assert isinstance(rowid, int) and rowid > 0
    # Update affects 1 row: execute() still returns lastrowid (not rowcount),
    # only execute_count() is authoritative for affected rows.
    update_rowid = db.execute("UPDATE settings SET value='v2' WHERE key='k_semantics'")
    assert isinstance(update_rowid, int)
    assert db.execute_count("UPDATE settings SET value='v3' WHERE key='k_semantics'") == 1
    assert db.execute_count("UPDATE settings SET value='v4' WHERE key='missing'") == 0