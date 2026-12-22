"""Machine-checked architecture invariants for the collaboration kernel.

These tests avoid real models and Git/network effects where possible.  They
cover the first executable slice of INV-01/02/03/04/05/06/07/08/09.  Remaining
invariants are intentionally not marked as complete until their runtime paths
are wired beyond pure helpers.
"""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_workbench.domain.entities import Collaboration, ModelConfig, Session, Task
from agent_workbench.messaging.bus import DurableMessageBus
from agent_workbench.runtime.events import EventBus
from agent_workbench.runtime.execution_identity import (
    bind_execution_identity,
    current_execution_identity,
    derive_execution_identity,
    reset_execution_identity,
)
from agent_workbench.runtime.task_planning import StageStateError, TaskPlanningService
from agent_workbench.runtime.turn_policy import (
    deep_freeze,
    fail_closed_permissions,
    gate_capable,
    immutable_permissions,
    policy_hash,
    resolve_turn_authorization,
    turn_permissions,
)
from agent_workbench.runtime.verification import (
    GateBindingAmbiguous,
    resolve_bound_stage_gate,
    validate_stage_role_assignment,
)
from agent_workbench.storage.database import Database
from agent_workbench.storage.migrations import MIGRATIONS, apply_migrations, current_version
from agent_workbench.storage.repositories import Repository


def _git_commit(ws: Path, message: str) -> str:
    import subprocess

    subprocess.run(["git", "add", "-A"], cwd=ws, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=test", "-c", "user.email=test@example.com",
         "commit", "--allow-empty", "-m", message],
        cwd=ws, check=True, capture_output=True,
    )
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ws, check=True, capture_output=True, text=True,
    ).stdout.strip()


def _setup(tmp_path: Path, *, adapters: dict[str, str] | None = None):
    db = Database(tmp_path / "invariants.db")
    result = apply_migrations(db)
    assert result.to_version >= 40
    repo = Repository(db)
    model = repo.models.create(ModelConfig(
        id="m1", display_name="T", provider="deepseek",
        base_url="https://api.example.com", model_id="model", context_limit=8000,
    ))
    ws = tmp_path / "ws"
    baseline = ws / "tests" / "baseline"
    baseline.mkdir(parents=True)
    (baseline / "test_base.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    import subprocess

    subprocess.run(["git", "init"], cwd=ws, check=True, capture_output=True)
    _git_commit(ws, "base")
    adapters = adapters or {}
    for sid in ("s1", "s2", "s3"):
        repo.sessions.create(Session(
            id=sid, name=sid, model_config_id=model.id, model_snapshot=model.snapshot(),
            workspace_path=str(ws),
            adapter_type=adapters.get(sid, "pydantic_ai"),
            permissions={"read": True, "write": sid == "s1", "terminal": sid == "s1"},
        ))
    repo.tasks.create(Task(
        id="t1", title="invariants", goal="prove kernel behavior", owner_session_id="s1",
    ), session_ids=["s1", "s2", "s3"])
    delivered: list[dict] = []

    async def sink(action):
        delivered.append(action)

    svc = TaskPlanningService(repo, delivery_sink=sink, escalation_sink=sink)
    return SimpleNamespace(
        db=db, repo=repo, svc=svc, delivered=delivered, ws=ws,
    )


def _stage(stage_id: str = "st1", reviewer: str = "s2", verifier: str | None = "s3"):
    stage = {
        "stage_id": stage_id,
        "title": stage_id,
        "plan_item_id": f"pi-{stage_id}",
        "producer_session_id": "s1",
        "exit_criteria": ["done"],
        "depends_on": [],
        "baseline_paths": ["tests/baseline"],
        "max_rework": 2,
        "max_reject": 1,
    }
    if reviewer:
        stage["reviewer_session_id"] = reviewer
    if verifier:
        stage["verifier_session_id"] = verifier
    return stage


async def _plan(ctx: SimpleNamespace, stages: list[dict] | None = None):
    selected = stages or [_stage()]
    ctx.svc.set_baseline("t1", [
        {"id": f"pi-{s['stage_id']}", "title": s["title"], "criteria": "done"}
        for s in selected
    ])
    await ctx.svc.plan_stages("t1", selected)


def _trigger(ctx: SimpleNamespace, stage_id: str) -> str:
    for event in ctx.svc.list_stage_events("t1"):
        if event["kind"] == "stage.unlocked" and (event.get("payload") or {}).get("stage_id") == stage_id:
            return str((event.get("payload") or {}).get("intent_ref") or event["event_id"])
    raise AssertionError("missing unlock event")


async def _submit(ctx: SimpleNamespace, stage_id: str = "st1"):
    (ctx.ws / "work.py").write_text("VALUE = 1\n", encoding="utf-8")
    sha = _git_commit(ctx.ws, "producer change")
    return await ctx.svc.submit_artifact_async(
        "t1", stage_id, ref=f"artifact://{stage_id}/1", summary="v1",
        actor_session_id="s1", request_review=True,
        intent_ref=_trigger(ctx, stage_id), commit_sha=sha,
    )


# INV-01 / L1 ----------------------------------------------------------------

def test_effective_turn_policy_overrides_original_session_permissions():
    session = SimpleNamespace(permissions={"read": True, "write": True, "terminal": True})
    deps = SimpleNamespace(permissions={"read": True, "write": False, "terminal": False})

    assert turn_permissions(session, deps)["terminal"] is False
    assert turn_permissions(session, None)["write"] is True
    assert fail_closed_permissions() == {
        "read": True, "write": False, "terminal": False, "dangerous": False,
    }
    snapshot = immutable_permissions({"read": True, "write": False})
    with pytest.raises(TypeError):
        snapshot["write"] = True  # type: ignore[index]
    nested = deep_freeze({"deny": ["run_command"], "meta": {"roles": {"reviewer"}}})
    with pytest.raises(AttributeError):
        nested["deny"].append("write_file")  # type: ignore[union-attr]
    with pytest.raises(AttributeError):
        nested["meta"]["roles"].add("verifier")  # type: ignore[union-attr]
    h1 = policy_hash({"read": True, "write": False}, gate_role="reviewer")
    h2 = policy_hash({"read": True, "write": False}, gate_role="reviewer")
    h3 = policy_hash({"read": True, "write": True}, gate_role="reviewer")
    h4 = policy_hash(
        {"read": True}, deny_tools=["run_command"], gate_role="reviewer",
    )
    h5 = policy_hash(
        {"read": True}, deny_tools=["run_command"], allow_tools=["run_verification"],
        gate_role="reviewer",
    )
    h6 = policy_hash(
        {"read": True}, deny_tools=["run_command"], gate_role="reviewer",
        security_fail_closed=True,
    )
    assert h1 == h2 and h1 != h3 and len(h1) == 20
    assert len({h4, h5, h6}) == 3


def test_authorization_layers_keep_group_grants_but_gate_deny_wins():
    permissions, policy, audit_readonly = resolve_turn_authorization(
        base_permissions={"read": True, "write": False},
        group_tool_policy={"permissions": {"write": True}, "deny": ["dangerous_tool"]},
        gate_role=None,
        plan_approver_mode=False,
        audit_readonly_member=False,
        security_unavailable=False,
    )
    assert permissions["write"] is True
    assert audit_readonly is False
    assert list(policy["deny"]) == ["dangerous_tool"]

    gated, gate_policy, gate_audit = resolve_turn_authorization(
        base_permissions={"read": True, "write": True, "terminal": True},
        group_tool_policy={"permissions": {"write": True}, "deny": ["custom_deny"]},
        gate_role="reviewer",
        plan_approver_mode=False,
        audit_readonly_member=False,
        security_unavailable=False,
    )
    assert gated == {
        "read": True, "write": False, "terminal": False, "dangerous": False,
    }
    assert gate_audit is False
    assert list(gate_policy["allow"]) == []
    assert set(gate_policy["deny"]) == {
        "custom_deny", "write_file", "apply_patch", "run_command",
    }
    with pytest.raises(TypeError):
        gate_policy["deny"] = ("mutated",)  # type: ignore[index]
    with pytest.raises(AttributeError):
        gate_policy["deny"].append("mutated")  # type: ignore[union-attr]

    failed, failed_policy, _ = resolve_turn_authorization(
        base_permissions={"read": True, "write": True, "terminal": True},
        group_tool_policy={"deny": ["custom_deny"]},
        gate_role=None,
        plan_approver_mode=False,
        audit_readonly_member=False,
        security_unavailable=True,
    )
    assert failed["write"] is False and failed["terminal"] is False
    assert failed_policy["security_fail_closed"] is True
    assert "custom_deny" in failed_policy["deny"]
    assert "execute_shell" in failed_policy["deny"]


def test_non_gate_adapters_cannot_accept_review_or_verifier_roles():
    assert gate_capable("pydantic_ai", "reviewer")
    assert not gate_capable("codex", "reviewer")
    assert not gate_capable("web_playwright", "verifier")

    error = validate_stage_role_assignment(
        stage_id="st1", producer_session_id="s1", reviewer_session_id="s2",
        verifier_session_id="s3",
        adapter_types={"s1": "pydantic_ai", "s2": "codex", "s3": "pydantic_ai"},
    )
    assert error and "reviewer" in error and "codex" in error

    assert validate_stage_role_assignment(
        stage_id="st1", producer_session_id="s1", reviewer_session_id="s2",
        verifier_session_id="s3",
        adapter_types={"s1": "pydantic_ai", "s2": "pydantic_ai", "s3": "pydantic_ai"},
    ) is None


def test_execution_identity_is_runtime_derived_and_persisted(tmp_path: Path):
    ctx = _setup(tmp_path)
    turn = ctx.repo.turns.create(
        turn_id="turn-exec-1", session_id="s1", trigger="delivery", task_id="t1",
        causation_id="stage-event:delivery:s2:r3", source_delivery_id="dlv-1",
    )
    identity = derive_execution_identity(
        session=SimpleNamespace(id="s1", agent_id="agent-1"),
        turn=turn,
        policy_hash="policy-hash",
        stage={"stage_id": "st1", "current_revision": 3},
        gate_role="reviewer",
        delivery_attempt=2,
    )

    assert identity.agent_id == "agent-1"
    assert identity.run_id == identity.turn_id == "turn-exec-1"
    assert identity.assignment_id == "stage-event:delivery:s2:r3"
    assert identity.attempt_id == "turn-exec-1"
    assert identity.revision == 3 and identity.delivery_attempt == 2

    ctx.repo.turns.set_execution_context(turn.id, identity.to_dict())
    loaded = ctx.repo.turns.get(turn.id)
    assert loaded is not None and loaded.execution_context == identity.to_dict()

    def _insert_stage_event(conn):
        return ctx.repo.planning.insert_stage_event(
            conn,
            stream_id="task-t1",
            seq=1,
            event_id="sevt-identity-1",
            kind="stage.updated",
            payload={"stage_id": "st1"},
            actor_session_id="s1",
            turn_id=identity.turn_id,
            assignment_id=identity.assignment_id,
            attempt_id=identity.attempt_id,
            policy_hash=identity.policy_hash,
        )

    stage_event = ctx.db.run_transaction(_insert_stage_event)
    assert stage_event["turn_id"] == turn.id
    assert stage_event["assignment_id"] == identity.assignment_id
    reloaded_event = ctx.repo.planning.find_stage_event("sevt-identity-1")
    assert reloaded_event is not None and reloaded_event["policy_hash"] == "policy-hash"

    token = bind_execution_identity(identity)
    try:
        assert current_execution_identity() == identity
        with pytest.raises(AttributeError):
            identity.revision = 99  # type: ignore[misc]
    finally:
        reset_execution_identity(token)
    assert current_execution_identity() is None


# INV-06 / L2 ----------------------------------------------------------------

@pytest.mark.asyncio
async def test_repeated_projection_rebuild_does_not_append_plan_events(tmp_path: Path):
    ctx = _setup(tmp_path)
    await _plan(ctx)
    before = ctx.svc.repo.planning.list_plan_events("t1")
    assert any(e["kind"] == "plan.stage_generated" for e in before)

    for _ in range(100):
        ctx.svc.rebuild_projection("t1")

    after = ctx.svc.repo.planning.list_plan_events("t1")
    assert [e["event_id"] for e in after] == [e["event_id"] for e in before]


# INV-05 / L2 ----------------------------------------------------------------

@pytest.mark.asyncio
async def test_baseline_lock_failure_blocks_review_request(tmp_path: Path, monkeypatch):
    ctx = _setup(tmp_path)
    await _plan(ctx)

    def fail_lock(**_kwargs):
        raise RuntimeError("simulated locked database")

    monkeypatch.setattr(ctx.svc.repo.planning, "lock_stage_baseline", fail_lock)
    with pytest.raises(StageStateError, match="基线锁定失败"):
        await _submit(ctx)

    kinds = [e["kind"] for e in ctx.svc.list_stage_events("t1")]
    assert "artifact.submitted" not in kinds
    assert "review.requested" not in kinds
    assert ctx.svc.get_stage_sync("t1")["stages"][0]["status"] != "awaiting_review"


# INV-03 + INV-04 / L2 --------------------------------------------------------

@pytest.mark.asyncio
async def test_stage_outbox_commits_delivery_and_duplicate_keys_are_ignored(tmp_path: Path):
    ctx = _setup(tmp_path)
    await _plan(ctx)
    await _submit(ctx)

    outbox = ctx.db.query(
        "SELECT * FROM event_outbox WHERE task_id='t1' AND kind LIKE 'stage.%'"
    )
    assert outbox
    assert all(row["status"] == "published" for row in outbox)
    assert ctx.delivered
    first_review = next(d for d in ctx.delivered if d["metadata"]["kind"] == "review_requested")
    assert first_review["idempotency_key"]

    # Replaying the same outbox insert in another transaction is a no-op.
    source = next(row for row in outbox if row["effect_type"] == "delivery")
    import json

    source_key = source["idempotency_key"]
    source_payload = json.loads(source["payload_json"])
    before = ctx.db.scalar(
        "SELECT COUNT(*) FROM event_outbox WHERE task_id='t1' AND kind LIKE 'stage.%'"
    )
    with ctx.db.transaction() as conn:
        ctx.repo.outbox.append(
            conn, event_id=source_key, kind="stage.delivery", payload=source_payload,
            task_id="t1", idempotency_key=source_key, effect_type="delivery",
        )
    after = ctx.db.scalar(
        "SELECT COUNT(*) FROM event_outbox WHERE task_id='t1' AND kind LIKE 'stage.%'"
    )
    assert before == after


@pytest.mark.asyncio
async def test_bus_causation_key_prevents_duplicate_stage_delivery(tmp_path: Path):
    ctx = _setup(tmp_path)
    ctx.repo.collaborations.create(Collaboration(
        id="col1", mode="relay", initiator_session_id="s1", partner_session_id="s2",
        direction="one_way", status="running", max_deliveries=100,
        initial_task="stage ask", task_id="t1",
    ))
    ctx.repo.collaborations.add_member("col1", "s1", "member")
    ctx.repo.collaborations.add_member("col1", "s2", "member")
    bus = DurableMessageBus(ctx.repo, EventBus())

    first, reason1 = await bus.enqueue(
        collaboration_id="col1", sender_session_id="s1", recipient_session_id="s2",
        body="review", task_id="t1", causation_id="stage-delivery:evt1:review:s2",
    )
    second, reason2 = await bus.enqueue(
        collaboration_id="col1", sender_session_id="s1", recipient_session_id="s2",
        body="review", task_id="t1", causation_id="stage-delivery:evt1:review:s2",
    )
    assert first is not None and reason1 == "queued"
    assert second is None and reason2 == "重复投递已忽略"
    assert ctx.repo.deliveries.pending_count("s2") == 1


# INV-07 / L2 explicit gate binding primitive --------------------------------

def test_parallel_gates_require_explicit_stage_or_revision_binding():
    sync = {"stages": [
        {
            "stage_id": "st-a", "seq": 1, "status": "awaiting_review",
            "producer_session_id": "s1", "reviewer_session_id": "s2",
            "verifier_session_id": "s3", "current_revision": 1,
        },
        {
            "stage_id": "st-b", "seq": 2, "status": "awaiting_review",
            "producer_session_id": "s1", "reviewer_session_id": "s2",
            "verifier_session_id": "s3", "current_revision": 3,
        },
    ]}

    with pytest.raises(GateBindingAmbiguous):
        resolve_bound_stage_gate(sync, "s2")

    stage, role = resolve_bound_stage_gate(sync, "s2", stage_id="st-b", revision=3)
    assert role == "reviewer" and stage["stage_id"] == "st-b"
    assert resolve_bound_stage_gate(sync, "s2", stage_id="missing") == (None, None)


def test_migration_40_upgrades_version_39_and_preserves_outbox(tmp_path: Path):
    db = Database(tmp_path / "m39.db")
    with db.transaction() as conn:
        conn.execute(
            "CREATE TABLE schema_migrations "
            "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        for version, script in MIGRATIONS:
            if version >= 40:
                continue
            conn.executescript(script)
            conn.execute(
                "INSERT INTO schema_migrations(version, applied_at) "
                "VALUES (?, datetime('now'))",
                (version,),
            )
        conn.execute(
            """
            INSERT INTO event_outbox(id, event_id, kind, status, payload_json, created_at)
            VALUES ('obx-old', 'evt-old', 'legacy.event', 'pending', '{}',
                    '2026-12-23T00:00:00+00:00')
            """
        )

    assert current_version(db) == 39
    result = apply_migrations(db)
    assert result.from_version == 39 and result.applied == [40, 41]
    row = db.query_one(
        "SELECT status, effect_type, attempts, available_at "
        "FROM event_outbox WHERE id='obx-old'"
    )
    assert tuple(row) == ("pending", "event", 0, "2026-12-23T00:00:00+00:00")
    assert db.scalar("PRAGMA integrity_check") == "ok"


# INV-08 / storage ------------------------------------------------------------

def test_sqlite_concurrent_immediate_transactions_keep_consistent_count(tmp_path: Path):
    db = Database(tmp_path / "locks.db")
    with db.transaction() as conn:
        conn.execute("CREATE TABLE counter (id INTEGER PRIMARY KEY, value INTEGER NOT NULL)")
        conn.executemany("INSERT INTO counter(value) VALUES (?)", [(0,)] * 5)

    def worker():
        for _ in range(20):
            with db.transaction() as conn:
                value = conn.execute("SELECT value FROM counter WHERE id=1").fetchone()[0]
                conn.execute("UPDATE counter SET value=? WHERE id=1", (value + 1,))

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert db.scalar("SELECT value FROM counter WHERE id=1") == 80
    assert db.scalar("SELECT COUNT(*) FROM counter") == 5


# INV-09 / hot path guard -----------------------------------------------------

def test_turn_stage_sync_does_not_run_push_git_inspection(tmp_path: Path):
    ctx = _setup(tmp_path)

    def forbidden_inspect(*_args, **_kwargs):
        raise AssertionError("turn context must not synchronously inspect Git push gate")

    ctx.svc.push_gate = SimpleNamespace(inspect=forbidden_inspect)
    sync = ctx.svc.get_stage_sync("t1", include_push=False)
    assert sync["task_id"] == "t1"

    pipeline_source = (
        Path(__file__).resolve().parents[1]
        / "src" / "agent_workbench" / "runtime" / "execution_pipeline.py"
    ).read_text(encoding="utf-8")
    assert "get_stage_sync(\n                    planning_task_id, include_push=False" in pipeline_source
