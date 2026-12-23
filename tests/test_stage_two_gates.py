"""三角色 / 两道独立关口：Worker -> Reviewer A（测试/结论） -> Verifier B（完成度事件审计）。"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_workbench.domain.entities import ModelConfig, Session, Task
from agent_workbench.runtime.execution_identity import (
    ExecutionIdentity,
    bind_execution_identity,
    reset_execution_identity,
)
from agent_workbench.runtime.task_planning import (
    PlanningError,
    StageStateError,
    TaskPlanningService,
)
from agent_workbench.runtime.verification import resolve_stage_gate
from agent_workbench.storage.database import Database
from agent_workbench.storage.migrations import apply_migrations
from agent_workbench.storage.repositories import Repository
from agent_workbench.tools.registry import build_default_registry


def _git(ws: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(ws), *args], capture_output=True, text=True, check=True,
    )
    return proc.stdout.strip()


def _commit(ws: Path, message: str) -> str:
    _git(ws, "add", "-A")
    _git(ws, "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "--allow-empty", "-m", message)
    return _git(ws, "rev-parse", "HEAD")


def _setup(tmp_path: Path):
    db = Database(tmp_path / "two_gates.db")
    applied = apply_migrations(db)
    assert 39 in applied.applied
    repo = Repository(db)
    model = repo.models.create(ModelConfig(
        id="m1", display_name="T", provider="deepseek",
        base_url="https://api.deepseek.com", model_id="deepseek-chat", context_limit=8000,
    ))
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "tests" / "baseline").mkdir(parents=True)
    (ws / "tests" / "baseline" / "test_base.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    _git(ws, "init")
    _commit(ws, "base")
    for sid in ("s1", "s2", "s3"):
        repo.sessions.create(Session(
            id=sid, name=f"session {sid}", model_config_id=model.id,
            model_snapshot=model.snapshot(), workspace_path=str(ws),
            permissions={"read": True, "write": sid == "s1", "terminal": sid == "s1"},
        ))
    repo.tasks.create(Task(
        id="t1", title="two gates", goal="两道独立关口", owner_session_id="s1",
    ), session_ids=["s1", "s2", "s3"])
    deliveries: list[dict] = []

    async def sink(delivery):
        deliveries.append(delivery)

    svc = TaskPlanningService(repo, delivery_sink=sink, escalation_sink=sink)
    return repo, svc, deliveries, ws


def _stages(verifier: str | None = "s3", reviewer: str | None = "s2"):
    stage = {
        "stage_id": "st1", "title": "实现", "plan_item_id": "pi1",
        "producer_session_id": "s1", "exit_criteria": ["单测通过"],
        "depends_on": [], "baseline_paths": ["tests/baseline"],
        "max_rework": 2, "max_reject": 1,
    }
    if reviewer is not None:
        stage["reviewer_session_id"] = reviewer
    if verifier is not None:
        stage["verifier_session_id"] = verifier
    return [stage]


def _suggestion() -> dict[str, str]:
    return {
        "failed_criteria": "单测通过",
        "reason": "test failed",
        "expected_change": "修复失败测试并重新提交",
        "scope_limit": "仅当前阶段范围",
    }


def _trigger_ref(svc: TaskPlanningService, stage_id: str) -> str:
    for ev in svc.list_stage_events("t1"):
        if ev["kind"] == "stage.unlocked" and (ev.get("payload") or {}).get("stage_id") == stage_id:
            payload = ev.get("payload") or {}
            return str(payload.get("intent_ref") or ev["event_id"])
    raise AssertionError("missing stage.unlocked")


async def _artifacts_ready(svc: TaskPlanningService, ws: Path) -> str:
    svc.set_baseline("t1", [{"id": "pi1", "title": "实现", "criteria": "单测通过"}])
    await svc.plan_stages("t1", _stages())
    (ws / "src").mkdir(exist_ok=True)
    (ws / "src" / "work.py").write_text("VALUE = 1\n", encoding="utf-8")
    sha = _commit(ws, "producer work")
    await svc.submit_artifact_async(
        "t1", "st1", ref="artifact://st1/v1", summary="v1", actor_session_id="s1",
        request_review=True, intent_ref=_trigger_ref(svc, "st1"), commit_sha=sha,
    )
    return sha


@pytest.mark.asyncio
async def test_three_role_validation_and_independent_two_gates(tmp_path: Path):
    repo, svc, deliveries, ws = _setup(tmp_path)
    # 角色两两不同强制校验
    svc.set_baseline("t1", [{"id": "pi1", "title": "实现", "criteria": "单测通过"}])
    with pytest.raises(PlanningError):
        await svc.plan_stages("t1", _stages(verifier="s2"))
    with pytest.raises(PlanningError):
        await svc.plan_stages("t1", _stages(verifier="s1"))
    with pytest.raises(PlanningError):
        await svc.plan_stages("t1", _stages(reviewer=None, verifier="s3"))

    sha = await _artifacts_ready(svc, ws)
    sync = svc.get_stage_sync("t1")
    stage = sync["stages"][0]
    assert stage["verifier_session_id"] == "s3"
    assert stage["status"] == "awaiting_review"
    assert deliveries[-1]["recipient_session_id"] == "s2"
    assert deliveries[-1]["metadata"]["kind"] == "review_requested"
    assert resolve_stage_gate(sync, "s2")[1] == "reviewer"
    assert resolve_stage_gate(sync, "s3") == (None, None)

    # Verifier B 不能抢跑
    with pytest.raises(Exception):
        svc.report_completion_review(
            "t1", "st1", 1, requested_decision="pass", summary="skip A",
            causal_consistency={"responds_to_ask": {"ok": True, "detail": "ok"}},
            actor_session_id="s3",
        )

    # Reviewer A pass 只到 awaiting_verification，不完成阶段
    review = await svc.report_review_async(
        "t1", "st1", 1, requested_decision="pass", summary="tests green",
        checks=[{"name": "test", "cmd": "python -m pytest -q", "exit_code": 0, "summary": "1 passed"}],
        replay={"verification_binding": "commit", "verified_commit": sha, "commands": ["python -m pytest -q"]},
        actor_session_id="s2",
    )
    assert review["verification_report"]["gate_role"] == "reviewer"
    stage = svc.get_stage_sync("t1")["stages"][0]
    assert stage["status"] == "awaiting_verification"
    assert deliveries[-1]["recipient_session_id"] == "s3"
    assert deliveries[-1]["metadata"]["kind"] == "verification_requested"
    kinds = [e["kind"] for e in svc.list_stage_events("t1")]
    assert "verification.requested" in kinds and "stage.passed" not in kinds
    assert resolve_stage_gate(svc.get_stage_sync("t1"), "s2") == (None, None)
    assert resolve_stage_gate(svc.get_stage_sync("t1"), "s3")[1] == "verifier"

    # Reviewer A 不能重复签 Verifier，producer 不能代签
    with pytest.raises(Exception):
        svc.report_completion_review(
            "t1", "st1", 1, requested_decision="pass", summary="self",
            causal_consistency={"responds_to_ask": {"ok": True, "detail": "ok"}},
            actor_session_id="s1",
        )
    with pytest.raises(Exception):
        svc.report_completion_review(
            "t1", "st1", 1, requested_decision="pass", summary="A as B",
            causal_consistency={"responds_to_ask": {"ok": True, "detail": "ok"}},
            actor_session_id="s2",
        )

    # Verifier B pass 才真正 passed
    completion = await svc.report_completion_review_async(
        "t1", "st1", 1, requested_decision="pass", summary="events prove completion",
        causal_consistency={"responds_to_ask": {"ok": True, "detail": "artifact matches ask"}},
        actor_session_id="s3",
    )
    assert completion["verification_report"]["gate_role"] == "verifier"
    assert completion["verification_report"]["causal_passed"] is True
    final = svc.get_stage_sync("t1")["stages"][0]
    assert final["status"] == "passed"
    assert len(final["reviews"]) == 2
    assert {r["gate_role"] for r in final["reviews"]} == {"reviewer", "verifier"}
    reports = [r for r in final["verification_reports"] if r["revision"] == 1]
    assert {r["gate_role"] for r in reports} == {"reviewer", "verifier"}
    assert [e["kind"] for e in svc.list_stage_events("t1")].count("stage.passed") == 1


@pytest.mark.asyncio
async def test_verifier_rework_returns_to_producer_and_reviewer_failed_check_blocks(tmp_path: Path):
    _, svc, _, ws = _setup(tmp_path)
    await _artifacts_ready(svc, ws)

    # Reviewer A 请求 pass 但客观 exit code=1 -> 强制 rework，不进入第二关
    bad = await svc.report_review_async(
        "t1", "st1", 1, requested_decision="pass", summary="looks ok",
        checks=[{"name": "test", "cmd": "python -m pytest -q", "exit_code": 1, "summary": "failed"}],
        suggestions=[_suggestion()], replay={"verification_binding": "commit"},
        actor_session_id="s2",
    )
    assert bad["verification_report"]["decision"] == "rework"
    assert svc.get_stage_sync("t1")["stages"][0]["status"] == "reworking"

    # revision 2 重新提交，Reviewer pass；Verifier B 以因果不符 rework -> 回 producer
    await svc.submit_artifact_async(
        "t1", "st1", ref="artifact://st1/v2", summary="v2", actor_session_id="s1",
        request_review=True, intent_ref=_trigger_ref(svc, "st1"),
    )
    ok = await svc.report_review_async(
        "t1", "st1", 2, requested_decision="pass", summary="green",
        checks=[{"name": "test", "cmd": "python -m pytest -q", "exit_code": 0, "summary": "1 passed"}],
        replay={"verification_binding": "commit"}, actor_session_id="s2",
    )
    assert ok["verification_report"]["decision"] == "pass"
    rejected = await svc.report_completion_review_async(
        "t1", "st1", 2, requested_decision="pass", summary="did not answer the ask",
        causal_consistency={"responds_to_ask": {"ok": False, "detail": "artifact is off-scope"}},
        suggestions=[_suggestion()], actor_session_id="s3",
    )
    assert rejected["verification_report"]["decision"] == "rework"
    stage = svc.get_stage_sync("t1")["stages"][0]
    assert stage["status"] == "reworking"
    assert stage["attempt"] == 2


def test_registry_three_role_toolsets_are_isolated(tmp_path: Path):
    registry = build_default_registry()
    session = SimpleNamespace(permissions={"read": True, "write": False, "terminal": False}, tool_policy={})

    reviewer_names = {s.name for s in registry.for_session(
        session=session, workspace=tmp_path, collaboration_mode=None,
        planning_mode=True, reviewer_gate_mode=True,
    )}
    assert reviewer_names == {"run_verification", "report_review"}

    verifier_names = {s.name for s in registry.for_session(
        session=session, workspace=tmp_path, collaboration_mode=None,
        planning_mode=True, completion_verifier_mode=True,
    )}
    assert "report_completion_review" in verifier_names
    assert not ({"run_verification", "report_review", "report_verification", "run_command", "write_file", "apply_patch"} & verifier_names)


@pytest.mark.asyncio
async def test_review_evidence_reference_audit_checks_durable_tool_call(tmp_path: Path):
    repo, svc, _, _ = _setup(tmp_path)
    repo.turns.create(turn_id="turn-1", session_id="s2", trigger="test", task_id="t1")
    repo.tool_calls.start(
        tool_call_id="tc-ok", session_id="s2", turn_id="turn-1", call_id="call-ok",
        tool_name="run_verification", args={"kind": "test"}, task_id="t1",
    )
    repo.tool_calls.finish(
        session_id="s2", call_id="call-ok", status="success", exit_code=0,
    )
    repo.tool_calls.start(
        tool_call_id="tc-foreign", session_id="s1", turn_id="turn-1",
        call_id="call-foreign", tool_name="run_verification", args={"kind": "test"},
        task_id="t1",
    )
    repo.tool_calls.finish(
        session_id="s1", call_id="call-foreign", status="success", exit_code=0,
    )
    identity = ExecutionIdentity(
        agent_id="s2", session_id="s2", run_id="turn-1", task_id="t1",
        stage_id="st1", assignment_id="assign-1", attempt_id="turn-1",
        turn_id="turn-1", revision=1, policy_hash="policy-hash",
    )
    token = bind_execution_identity(identity)
    try:
        valid = svc._audit_evidence_references(
            [{
                "name": "test", "cmd": "python -m pytest -q", "exit_code": 0,
                "summary": "passed", "tool_call_id": "call-ok",
            }],
            actor_session_id="s2",
        )
        assert valid == []

        missing = svc._audit_evidence_references(
            [{
                "name": "test", "cmd": "python -m pytest -q", "exit_code": 0,
                "summary": "passed", "tool_call_id": "call-missing",
            }],
            actor_session_id="s2",
        )
        assert missing[0]["dimension"] == "existence"

        mismatched_exit = svc._audit_evidence_references(
            [{
                "name": "test", "cmd": "python -m pytest -q", "exit_code": 1,
                "summary": "failed", "tool_call_id": "call-ok",
            }],
            actor_session_id="s2",
        )
        assert mismatched_exit[0]["dimension"] == "success"

        foreign = svc._audit_evidence_references(
            [{
                "name": "test", "cmd": "python -m pytest -q", "exit_code": 0,
                "summary": "passed", "tool_call_id": "call-foreign",
            }],
            actor_session_id="s2",
        )
        assert foreign[0]["dimension"] == "ownership"
    finally:
        reset_execution_identity(token)


@pytest.mark.asyncio
async def test_bound_gate_identity_rejects_stale_reports(tmp_path: Path):
    repo, svc, deliveries, ws = _setup(tmp_path)
    await _artifacts_ready(svc, ws)

    reviewer_identity = ExecutionIdentity(
        agent_id="s2", session_id="s2", run_id="turn-old", task_id="t1",
        stage_id="st2", assignment_id="assign-old", attempt_id="turn-old",
        turn_id="turn-old", revision=1, policy_hash="policy-hash",
    )
    token = bind_execution_identity(reviewer_identity)
    try:
        with pytest.raises(StageStateError, match="当前执行阶段 st2"):
            svc.report_review(
                "t1", "st1", 1, requested_decision="pass", summary="stale reviewer",
                checks=[{"name": "test", "cmd": "python -m pytest -q", "exit_code": 0}],
                replay={"verification_binding": "commit"}, actor_session_id="s2",
            )
    finally:
        reset_execution_identity(token)

    completion_identity = ExecutionIdentity(
        agent_id="s3", session_id="s3", run_id="turn-old", task_id="t2",
        stage_id="st1", assignment_id="assign-old", attempt_id="turn-old",
        turn_id="turn-old", revision=1, policy_hash="policy-hash",
    )
    token = bind_execution_identity(completion_identity)
    try:
        with pytest.raises(StageStateError, match="当前执行任务 t2"):
            svc.report_completion_review(
                "t1", "st1", 1, requested_decision="pass", summary="stale verifier",
                causal_consistency={"responds_to_ask": {"ok": True, "detail": "ok"}},
                actor_session_id="s3",
            )
    finally:
        reset_execution_identity(token)