"""Verifier（reviewer 角色专门化）四道关：只读隔离、客观优先、基线防篡改、可复现报告与 stage gate 接线。"""

from __future__ import annotations

import dataclasses
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_workbench.domain.entities import AgentGroup, ModelConfig, Session, Task
from agent_workbench.runtime.execution_identity import (
    ExecutionIdentity,
    bind_execution_identity,
    reset_execution_identity,
)
from agent_workbench.runtime.task_planning import (
    PlanningError,
    RevisionLockError,
    StageStateError,
    TaskPlanningService,
)
from agent_workbench.runtime.verification import (
    baseline_integrity_check,
    build_causal_suggestions,
    enforce_objective_verdict,
    evaluate_causal_consistency,
    hash_baseline_paths,
    render_causal_context,
    resolve_verifier_stage,
    validate_stage_roles_policy,
    validate_verifier_command,
)
from agent_workbench.storage.database import Database
from agent_workbench.storage.migrations import apply_migrations
from agent_workbench.storage.repositories import Repository
from agent_workbench.tools.context import SessionDeps
from agent_workbench.tools.meta_tools import report_verification, run_verification
from agent_workbench.tools.registry import build_default_registry


def _setup(tmp_path: Path, *, with_workspace: bool = False):
    db = Database(tmp_path / "verifier.db")
    applied = apply_migrations(db)
    assert 32 in applied.applied
    repo = Repository(db)
    model = repo.models.create(ModelConfig(
        id="m1", display_name="T", provider="deepseek",
        base_url="https://api.deepseek.com", model_id="deepseek-chat", context_limit=8000,
    ))
    ws = tmp_path / "producer_ws"
    ws.mkdir()
    (ws / "tests" / "baseline").mkdir(parents=True)
    (ws / "tests" / "baseline" / "test_base.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    _git(ws, "init")
    _git_commit(ws, {}, "base")
    for sid in ("s1", "s2"):
        repo.sessions.create(Session(
            id=sid, name=f"session {sid}", model_config_id=model.id,
            model_snapshot=model.snapshot(),
            workspace_path=str(ws) if with_workspace else None,
            permissions={"read": True, "write": sid == "s1", "terminal": sid == "s1"},
        ))
    repo.tasks.create(Task(
        id="t1", title="verifier gate", goal="四道关", owner_session_id="s1",
    ), session_ids=["s1", "s2"])
    deliveries: list[dict] = []
    escalations: list[dict] = []

    async def sink(delivery):
        deliveries.append(delivery)

    async def esc_sink(esc):
        escalations.append(esc)

    svc = TaskPlanningService(
        repo, delivery_sink=sink, escalation_sink=esc_sink,
    )
    return repo, svc, deliveries, escalations, ws


def _stages(*, max_rework: int = 2, baseline_paths=None):
    return [
        {
            "stage_id": "st1", "title": "实现", "plan_item_id": "pi1",
            "producer_session_id": "s1", "reviewer_session_id": "s2",
            "exit_criteria": ["单测通过"], "depends_on": [],
            "baseline_paths": baseline_paths or ["tests/baseline"],
            "max_rework": max_rework, "max_reject": 1,
        },
        {
            "stage_id": "st2", "title": "收尾", "plan_item_id": "pi2",
            "producer_session_id": "s1", "reviewer_session_id": "s2",
            "exit_criteria": ["可复现"], "depends_on": ["st1"],
            "baseline_paths": baseline_paths or ["tests/baseline"],
            "max_rework": max_rework, "max_reject": 1,
        },
    ]


def _deps(tmp_path: Path, svc, workspace: Path, checks: list[dict] | None = None, revision: int = 1) -> SessionDeps:
    try:
        head = _git(workspace, "rev-parse", "HEAD")
    except Exception:  # noqa: BLE001 - non-git fixture
        head = None
    return SessionDeps(
        session_id="s2", session_name="verifier", workspace_root=workspace,
        permissions={"read": True, "write": False, "terminal": False},
        attachments_dir=tmp_path / "attachments",
        planning=svc, planning_task_id="t1",
        verifier_mode=True, verifier_stage_id="st1", verifier_revision=revision,
        verifier_checks=checks if checks is not None else [],
        verifier_commit_sha=head,
    )


def _causal(ok: bool = True, detail: str = "responds to ask", **extra) -> dict:
    data = {"responds_to_ask": {"ok": ok, "detail": detail}}
    data.update(extra)
    return data


def _trigger_ref(svc: TaskPlanningService, stage_id: str) -> str:
    events = svc.list_stage_events("t1")
    picked = None
    for ev in events:
        if ev["kind"] in ("stage.unlocked", "rework.requested") and (ev.get("payload") or {}).get("stage_id") == stage_id:
            picked = ev
    assert picked is not None
    return str((picked.get("payload") or {}).get("intent_ref") or picked["event_id"])


def _suggestion() -> dict[str, str]:
    return {
        "failed_criteria": "单测通过",
        "reason": "test_calc failed",
        "expected_change": "修复 calc 并补边界用例",
        "scope_limit": "仅 src/calc.py 与 tests/test_calc.py",
    }


def _git(ws: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(ws), *args], capture_output=True, text=True, check=True,
    )
    return proc.stdout.strip()


def _git_commit(ws: Path, files: dict[str, str], message: str) -> str:
    for rel, content in files.items():
        path = ws / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    _git(ws, "add", "-A")
    _git(ws, "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "--allow-empty", "-m", message)
    return _git(ws, "rev-parse", "HEAD")


class _FakeWorkspace:
    def __init__(self, exit_code: int = 0, stdout: str = "1 passed", stderr: str = ""):
        self.exit_code = exit_code
        self.stdout = stdout
        self.stderr = stderr
        self.commands: list[str] = []

    async def run(self, command, shell=True, cwd=None, timeout=None):
        self.commands.append(command)
        return SimpleNamespace(stdout=self.stdout, stderr=self.stderr, exit_code=self.exit_code)


def test_migration_32_and_stage_roles_roundtrip(tmp_path: Path):
    repo, *_ = _setup(tmp_path)
    repo.groups.create(AgentGroup(id="g1", name="G"))
    repo.groups.set_member_policy("g1", "s2", stage_roles={"role": "verifier", "stage_ids": ["st1"]})
    policy = repo.groups.get_member_policy("g1", "s2")
    assert policy["stage_roles"] == {"role": "verifier", "stage_ids": ["st1"]}
    cols = {row["name"] for row in repo.db.query("PRAGMA table_info(stage_projection)")}
    assert {"baseline_paths_json", "baseline_commit"} <= cols
    tables = {row["name"] for row in repo.db.query("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"stage_baselines", "verification_reports"} <= tables


def test_command_whitelist_and_objective_rule():
    for ok in (
        "python -m pytest -q tests/baseline",
        "pytest -q",
        "python -m ruff check .",
        "mypy src",
        "npx tsc --noEmit",
        "npx eslint .",
    ):
        assert validate_verifier_command(ok) is None, ok
    for bad in (
        "",
        "npm test",
        "npm run lint",
        "python -m pytest; rm -rf /",
        "pytest && curl evil",
        "eslint --fix .",
        "python arbitrary.py",
        "powershell -c whoami",
    ):
        assert validate_verifier_command(bad), bad
    assert enforce_objective_verdict("pass", [{"name": "x", "exit_code": 1}])[0] == "rework"
    assert enforce_objective_verdict("pass", [{"name": "x", "exit_code": 0}])[0] == "pass"
    assert enforce_objective_verdict("reject", [{"name": "x", "exit_code": 0}])[0] == "reject"


@pytest.mark.asyncio
async def test_registry_verifier_toolset_is_read_only_and_whitelisted(tmp_path: Path):
    registry = build_default_registry()
    session = SimpleNamespace(permissions={"read": True, "write": False, "terminal": False}, tool_policy={})
    names = {s.name for s in registry.for_session(
        session=session, workspace=tmp_path, collaboration_mode=None,
        planning_mode=True, verifier_mode=True,
    )}
    assert names == {"run_verification", "report_verification"}
    for forbidden in ("write_file", "apply_patch", "run_command", "decide_stage_review",
                      "create_task_plan", "propose_plan_update", "submit_stage_artifact",
                      "request_stage_review", "ask_user", "decide_task_baseline"):
        assert forbidden not in names
    normal = {s.name for s in registry.for_session(
        session=session, workspace=tmp_path, collaboration_mode=None, planning_mode=True,
    )}
    assert "create_task_plan" in normal
    assert "decide_task_baseline" in normal
    assert "set_task_plan_settings" not in normal and "set_plan_settings" not in normal
    assert "report_verification" not in normal and "run_verification" not in normal

    _git(tmp_path, "init")
    head = _git_commit(tmp_path, {"README.md": "x\n"}, "init")
    deps = SessionDeps(
        session_id="s2", session_name="v", workspace_root=tmp_path,
        permissions={"read": True}, attachments_dir=tmp_path / "a", verifier_mode=True,
        verifier_commit_sha=head,
    )
    fake = _FakeWorkspace(exit_code=0, stdout="3 passed")
    out = json.loads(await run_verification(
        SimpleNamespace(deps=deps, workspace=fake, tool_call_id="call-42"),
        kind="lint", command="python -m ruff check .",
    ))
    assert out["passed"] is True and fake.commands == ["python -m ruff check ."]
    assert out["tool_call_id"] == "call-42"
    assert deps.verifier_checks and deps.verifier_checks[-1]["exit_code"] == 0
    assert deps.verifier_checks[-1]["tool_call_id"] == "call-42"
    denied = json.loads(await run_verification(
        SimpleNamespace(deps=deps, workspace=fake), kind="test", command="npm test",
    ))
    assert denied["status"] == "denied" and "VERIFIER_COMMAND_DENIED" in denied["error"]


@pytest.mark.asyncio
async def test_report_objective_override_rework_suggestions_and_escalation(tmp_path: Path):
    repo, svc, deliveries, escalations, ws = _setup(tmp_path, with_workspace=True)
    svc.set_baseline("t1", [{"id": "pi1", "title": "实现", "criteria": "单测通过"},
                            {"id": "pi2", "title": "收尾", "criteria": "可复现"}])
    await svc.plan_stages("t1", _stages(max_rework=1))
    await svc.submit_artifact_async(
        "t1", "st1", ref="artifact://st1/v1", summary="v1", actor_session_id="s1", request_review=True,
        intent_ref=_trigger_ref(svc, "st1"),
    )
    baseline = repo.planning.get_stage_baseline("st1")
    assert baseline is not None and "tests/baseline/test_base.py" in baseline["hashes"]
    # 客观失败 + 请求 pass + 无 suggestions：必须报错，不允许 pass
    deps_fail = _deps(tmp_path, svc, ws, checks=[{
        "name": "test", "cmd": "python -m pytest -q", "exit_code": 1,
        "summary": "1 failed", "evidence": "artifact://run/1",
    }])
    no_sugg = json.loads(await report_verification(
        SimpleNamespace(deps=deps_fail), "pass", summary="looks good",
        causal_consistency=_causal(),
    ))
    assert no_sugg["status"] == "error"
    # 带 suggestions：pass 被强制降级为 rework，并驱动 rework 投递注入建议
    deps = _deps(tmp_path, svc, ws, checks=[{
        "name": "test", "cmd": "python -m pytest -q", "exit_code": 1,
        "summary": "1 failed", "evidence": "artifact://run/1",
    }])
    out = json.loads(await report_verification(
        SimpleNamespace(deps=deps), "pass", summary="LLM thought ok", suggestions=[_suggestion()],
        causal_consistency=_causal(),
    ))
    assert out["status"] == "success"
    assert out["requested_decision"] == "pass" and out["decision"] == "rework"
    assert out["objective_passed"] is False
    assert "review.decided" in out["events"] and "rework.requested" in out["events"]
    delivery = deliveries[-1]
    assert delivery["metadata"]["kind"] == "rework"
    assert "test_calc failed" in delivery["body"] and "scope_limit" in delivery["body"]
    reports = svc.get_stage_sync("t1")["stages"][0]["verification_reports"]
    assert len(reports) == 1 and reports[0]["decision"] == "rework" and reports[0]["checks"][0]["exit_code"] == 1

    # revision 2 重新提交，再次失败 -> 超 max_rework -> escalated
    await svc.submit_artifact_async(
        "t1", "st1", ref="artifact://st1/v2", summary="v2", actor_session_id="s1", request_review=True,
        intent_ref=_trigger_ref(svc, "st1"),
    )
    deps2 = _deps(tmp_path, svc, ws, checks=[{
        "name": "test", "cmd": "python -m pytest -q", "exit_code": 1, "summary": "still failed", "evidence": "",
    }], revision=2)
    esc = json.loads(await report_verification(
        SimpleNamespace(deps=deps2), "rework", summary="still bad", suggestions=[_suggestion()],
        causal_consistency=_causal(),
    ))
    assert "stage.escalated" in esc["events"]
    assert len(escalations) == 1 and escalations[0]["reason"] == "max_rework"


@pytest.mark.asyncio
async def test_pass_unlocks_next_and_baseline_tamper_blocks_pass(tmp_path: Path):
    repo, svc, deliveries, _, ws = _setup(tmp_path, with_workspace=True)
    svc.set_baseline("t1", [{"id": "pi1", "title": "实现", "criteria": "单测通过"},
                            {"id": "pi2", "title": "收尾", "criteria": "可复现"}])
    await svc.plan_stages("t1", _stages())
    await svc.submit_artifact_async(
        "t1", "st1", ref="artifact://st1/v1", summary="v1", actor_session_id="s1", request_review=True,
        intent_ref=_trigger_ref(svc, "st1"),
    )
    # 超时无 suggestions 的 rework 被拒；全绿 pass 解锁 st2
    deps = _deps(tmp_path, svc, ws, checks=[{
        "name": "test", "cmd": "python -m pytest -q", "exit_code": 0, "summary": "3 passed", "evidence": "artifact://run/2",
    }])
    out = json.loads(await report_verification(
        SimpleNamespace(deps=deps), "pass", summary="all green",
        causal_consistency=_causal(),
    ))
    assert out["status"] == "success" and out["decision"] == "pass" and out["objective_passed"] is True
    event_kinds = [e["kind"] for e in svc.list_stage_events("t1")]
    assert "stage.passed" in event_kinds and "stage.unlocked" in event_kinds
    sync = svc.get_stage_sync("t1")
    st2 = {s["stage_id"]: s for s in sync["stages"]}["st2"]
    assert st2["status"] in ("unlocked", "in_progress")
    pass_reports = sync["stages"][0]["verification_reports"]
    commands = pass_reports[-1]["replay"]["commands"]
    assert "python -m pytest -q" in commands and any("baseline" in c for c in commands)

    # 第二关基线防篡改：producer 改了 tests/baseline，即使 run_verification 全绿也禁止 pass
    await svc.submit_artifact_async(
        "t1", "st2", ref="artifact://st2/v1", summary="v1", actor_session_id="s1", request_review=True,
        intent_ref=_trigger_ref(svc, "st2"),
    )
    (ws / "tests" / "baseline" / "test_base.py").write_text("def test_ok():\n    pass  # tampered\n", encoding="utf-8")
    tampered_commit = _git_commit(ws, {}, "tamper baseline in commit")
    deps2 = SessionDeps(
        session_id="s2", session_name="verifier", workspace_root=ws,
        permissions={"read": True}, attachments_dir=tmp_path / "a",
        planning=svc, planning_task_id="t1",
        verifier_mode=True, verifier_stage_id="st2", verifier_revision=1,
        verifier_checks=[{"name": "test", "cmd": "python -m pytest -q", "exit_code": 0, "summary": "passed", "evidence": ""}],
        verifier_commit_sha=tampered_commit,
    )
    tampered = json.loads(await report_verification(
        SimpleNamespace(deps=deps2), "pass", summary="green but tampered", suggestions=[_suggestion()],
        causal_consistency=_causal(),
    ))
    assert tampered["decision"] == "rework" and tampered["objective_passed"] is False
    report = tampered["report"]
    assert any(c["name"] == "baseline_tests" and c["exit_code"] == 1 for c in report["checks"])
    # 单元级：基线哈希与对比
    locked = {"stage_id": "st1", "paths": ["tests/baseline"], "hashes": hash_baseline_paths(ws, ["tests/baseline"])}
    assert baseline_integrity_check(locked, ws)["exit_code"] == 0


def test_resolve_verifier_stage_binding_and_effective_read_only():
    from agent_workbench.runtime.agent_builder import _effective_session

    sync = {"stages": [
        {"stage_id": "st1", "seq": 1, "status": "passed", "producer_session_id": "s1", "reviewer_session_id": "s2"},
        {"stage_id": "st2", "seq": 2, "status": "awaiting_review", "producer_session_id": "s1", "reviewer_session_id": "s2"},
        {"stage_id": "st3", "seq": 3, "status": "awaiting_review", "producer_session_id": "s2", "reviewer_session_id": "s2"},
    ]}
    picked = resolve_verifier_stage(sync, "s2")
    assert picked and picked["stage_id"] == "st2"
    assert resolve_verifier_stage(sync, "s1") is None
    assert resolve_verifier_stage({"stages": []}, "s2") is None
    session = Session(
        id="s2", name="v", model_config_id="m1", model_snapshot={},
        permissions={"read": True, "write": True, "terminal": True},
        tool_policy={"allow": ["read_file"], "deny": []},
    )
    deps = SessionDeps(
        session_id="s2", session_name="v", workspace_root=Path("."),
        permissions={"read": True}, attachments_dir=Path("."), verifier_mode=True,
        group_tool_policy={"permissions": {"write": True, "terminal": True}},
    )
    effective = _effective_session(session, deps)
    assert effective.permissions["write"] is False and effective.permissions["terminal"] is False
    assert effective.permissions["read"] is True and effective.tool_policy["allow"] == []


def test_baseline_integrity_changed_hash(tmp_path: Path):
    ws = tmp_path / "w"
    (ws / "tests" / "baseline").mkdir(parents=True)
    f = ws / "tests" / "baseline" / "test_a.py"
    f.write_text("assert True", encoding="utf-8")
    hashes = hash_baseline_paths(ws, ["tests/baseline"])
    locked = {"stage_id": "st1", "paths": ["tests/baseline"], "hashes": hashes}
    assert baseline_integrity_check(locked, ws)["exit_code"] == 0
    f.write_text("assert False", encoding="utf-8")
    changed = baseline_integrity_check(locked, ws)
    assert changed["exit_code"] == 1 and "tests/baseline/test_a.py" in changed["changed_files"]
    f.unlink()
    missing = baseline_integrity_check(locked, ws)
    assert missing["exit_code"] == 1


@pytest.mark.asyncio
async def test_causal_scope_violation_forces_rework_and_records_override(tmp_path: Path):
    """方案 B：越界改动由系统规则判 fail，pass 强制 rework，LLM 覆盖尝试被拒并记录。"""
    from agent_workbench.runtime.verification import render_causal_context

    repo, svc, deliveries, _, ws = _setup(tmp_path, with_workspace=True)
    _git(ws, "init")
    _git_commit(ws, {}, "base")
    commit = _git_commit(
        ws,
        {"src/calc.py": "def calc():\n    return 1\n", "src/out_of_scope.py": "HACK = True\n"},
        "calc + out of scope",
    )
    svc.set_baseline("t1", [{"id": "pi1", "title": "实现", "criteria": "单测通过"},
                            {"id": "pi2", "title": "收尾", "criteria": "可复现"}])
    stages = _stages()
    stages[0]["scope_paths"] = ["src/calc.py", "tests/test_calc.py"]
    stages[0]["scope_limit"] = "仅允许改 calc 与对应测试"
    await svc.plan_stages("t1", stages)
    # Producer 自报只列 scope 内路径（隐瞒 out_of_scope）：系统必须用 commit diff 权威判定。
    await svc.submit_artifact_async(
        "t1", "st1", ref="artifact://calc/v1", commit_sha=commit, summary="cache hack",
        actor_session_id="s1", request_review=True, intent_ref=_trigger_ref(svc, "st1"),
        changed_paths=["src/calc.py"],
    )
    causal_slice = svc.build_causal_slice("t1", "st1", 1)
    assert causal_slice["scope_paths"] == ["src/calc.py", "tests/test_calc.py"]
    assert set(causal_slice["artifact"]["changed_paths"]) == {"src/calc.py", "src/out_of_scope.py"}
    assert causal_slice["artifact"]["declared_changed_paths"] == ["src/calc.py"]
    assert causal_slice["artifact"]["changed_paths_source"] == "git_diff"
    prompt = render_causal_context(causal_slice)
    assert "<causal-context" in prompt and "responds_to_ask" in prompt
    assert causal_slice["trigger"]["event_id"] in prompt

    deps = _deps(tmp_path, svc, ws, checks=[{
        "name": "test", "cmd": "python -m pytest -q", "exit_code": 0, "summary": "3 passed", "evidence": "",
    }])
    # LLM 试图把规则检查全部声明为 ok / 由 llm 判定：系统必须忽略并记录 override_attempts。
    out = json.loads(await report_verification(
        SimpleNamespace(deps=deps), "pass", summary="objective green",
        causal_consistency=_causal(
            within_scope={"ok": True, "source": "llm", "detail": "looks scoped"},
            intent_ref_correct={"ok": True, "source": "llm"},
            no_decision_conflict={"ok": True, "source": "llm"},
        ),
    ))
    assert out["status"] == "success"
    assert out["requested_decision"] == "pass" and out["decision"] == "rework"
    assert out["objective_passed"] is True and out["causal_passed"] is False
    causal = out["report"]["causal_consistency"]
    checks = {c["name"]: c for c in causal["checks"]}
    assert checks["within_scope"]["ok"] is False and checks["within_scope"]["source"] == "rule"
    assert "src/out_of_scope.py" in checks["within_scope"]["detail"]
    assert checks["intent_ref_correct"]["ok"] is True
    assert checks["no_decision_conflict"]["ok"] is True
    assert {o["check"] for o in causal["override_attempts"]} == {
        "within_scope", "intent_ref_correct", "no_decision_conflict",
    }
    assert all(o["rejected"] for o in causal["override_attempts"])
    assert causal["scope_checked"] is True
    assert any("out_of_scope.py" in (s.get("reason") or "") for s in out["report"]["suggestions"])
    events = [e["kind"] for e in svc.list_stage_events("t1")]
    assert "review.decided" in events and "rework.requested" in events and "stage.passed" not in events
    stored = svc.get_stage_sync("t1")["stages"][0]["verification_reports"][-1]
    assert stored["causal_passed"] is False
    assert stored["causal_consistency"]["failed_checks"] == ["within_scope"]
    assert stored["causal_consistency"]["override_attempts"]
    decided_ev = [e for e in svc.list_stage_events("t1") if e["kind"] == "review.decided"][-1]
    assert decided_ev["payload"]["causal_consistency"]["override_attempts"]


@pytest.mark.asyncio
async def test_causal_intent_ref_and_llm_verdict_failure_force_rework(tmp_path: Path):
    repo, svc, _, _, ws = _setup(tmp_path, with_workspace=True)
    svc.set_baseline("t1", [{"id": "pi1", "title": "实现", "criteria": "单测通过"},
                            {"id": "pi2", "title": "收尾", "criteria": "可复现"}])
    await svc.plan_stages("t1", _stages())
    await svc.submit_artifact_async(
        "t1", "st1", ref="artifact://st1/wrong", summary="wrong task", actor_session_id="s1",
        request_review=True, intent_ref="sevt_wrong_intent",
    )
    deps = _deps(tmp_path, svc, ws, checks=[{
        "name": "test", "cmd": "python -m pytest -q", "exit_code": 0, "summary": "3 passed", "evidence": "",
    }])
    # 缺 causal_consistency 必须 error（不默认 pass）。
    missing = json.loads(await report_verification(
        SimpleNamespace(deps=deps), "pass", summary="no causal",
    ))
    assert missing["status"] == "error" and "causal_consistency" in missing["error"]
    missing_ok = json.loads(await report_verification(
        SimpleNamespace(deps=deps), "pass", summary="null ok",
        causal_consistency={"responds_to_ask": {"ok": None}},
    ))
    assert missing_ok["status"] == "error" and "responds_to_ask.ok" in missing_ok["error"]

    out = json.loads(await report_verification(
        SimpleNamespace(deps=deps), "pass", summary="tests green but wrong ask",
        causal_consistency=_causal(False, "changed cache instead of query path"),
    ))
    assert out["decision"] == "rework" and out["requested_decision"] == "pass"
    assert out["causal_passed"] is False
    causal = out["report"]["causal_consistency"]
    assert set(causal["failed_checks"]) == {"responds_to_ask", "intent_ref_correct"}
    assert causal["scope_checked"] is False
    criteria = {s["failed_criteria"] for s in out["report"]["suggestions"]}
    assert any("responds_to_ask" in c for c in criteria)
    assert any("intent_ref_correct" in c for c in criteria)
    assert "causal override" in out["report"]["summary"]


def test_causal_no_decision_conflict_and_scope_helpers():
    from agent_workbench.runtime.verification import path_in_scope

    assert path_in_scope("src/calc.py", ["src/calc.py"])
    assert path_in_scope("src/pkg/a.py", ["src/pkg"])
    assert not path_in_scope("tests/test_calc.py", ["src/calc.py"])
    slice_data = {
        "stage_id": "st1", "revision": 2,
        "scope_paths": [],
        "allowed_intent_refs": ["evt_new"],
        "trigger": {"event_id": "evt_new", "kind": "rework.requested", "intent_ref": "evt_new"},
        "review_request": {"revision": 2},
        "artifact": {
            "event_id": "evt_art2", "revision": 2, "ref": "artifact://bad",
            "intent_ref": "evt_new", "changed_paths": [],
        },
        "artifact_history": [
            {"revision": 1, "ref": "artifact://bad", "intent_ref": "evt_old", "decision": "reject"},
            {"revision": 2, "ref": "artifact://bad", "intent_ref": "evt_new", "decision": ""},
        ],
        "last_reject": {"seq": 5, "decision": "reject"},
        "last_unlock": {"seq": 8, "kind": "rework.requested"},
    }
    causal = evaluate_causal_consistency(slice_data, _causal())
    checks = {c["name"]: c for c in causal["checks"]}
    assert checks["no_decision_conflict"]["ok"] is False
    assert "artifact://bad" in checks["no_decision_conflict"]["detail"]
    assert causal["passed"] is False
    # reject 之后没有新 unlock/resume：即使 unlock seq 很大但 last_reject 更晚也冲突。
    slice_data["last_unlock"] = {"seq": 3}
    causal2 = evaluate_causal_consistency(slice_data, _causal())
    assert any("没有新的解锁" in c["detail"] for c in causal2["checks"] if c["name"] == "no_decision_conflict")


@pytest.mark.asyncio
async def test_causal_pass_uses_commit_diff_not_producer_declaration(tmp_path: Path):
    """Producer 声明不可信：scope 检查只认 commit diff；声明越界但实际 scope 内应 pass。"""
    repo, svc, _, _, ws = _setup(tmp_path, with_workspace=True)
    _git(ws, "init")
    _git_commit(ws, {}, "base")
    commit = _git_commit(ws, {"src/calc.py": "def calc():\n    return 2\n"}, "only scoped change")
    svc.set_baseline("t1", [{"id": "pi1", "title": "实现", "criteria": "单测通过"},
                            {"id": "pi2", "title": "收尾", "criteria": "可复现"}])
    stages = _stages()
    stages[0]["scope_paths"] = ["src/calc.py"]
    await svc.plan_stages("t1", stages)
    await svc.submit_artifact_async(
        "t1", "st1", ref="artifact://calc/v2", commit_sha=commit, summary="scoped change",
        actor_session_id="s1", request_review=True, intent_ref=_trigger_ref(svc, "st1"),
        changed_paths=["src/out_of_scope.py"],
    )
    causal_slice = svc.build_causal_slice("t1", "st1", 1)
    assert causal_slice["artifact"]["changed_paths"] == ["src/calc.py"]
    assert causal_slice["artifact"]["declared_changed_paths"] == ["src/out_of_scope.py"]
    deps = _deps(tmp_path, svc, ws, checks=[{
        "name": "test", "cmd": "python -m pytest -q", "exit_code": 0, "summary": "3 passed", "evidence": "",
    }])
    out = json.loads(await report_verification(
        SimpleNamespace(deps=deps), "pass", summary="scope ok",
        causal_consistency=_causal(True),
    ))
    assert out["status"] == "success" and out["decision"] == "pass"
    causal = out["report"]["causal_consistency"]
    assert causal["passed"] is True and causal["changed_paths"] == ["src/calc.py"]
    assert causal["changed_paths_source"] == "git_diff"


@pytest.mark.asyncio
async def test_scope_declared_without_authoritative_diff_fails_closed(tmp_path: Path):
    """声明 scope 但没有 commit diff（仅 producer 自报）时 within_scope 必须 fail。"""
    repo, svc, _, _, ws = _setup(tmp_path, with_workspace=True)
    svc.set_baseline("t1", [{"id": "pi1", "title": "实现", "criteria": "单测通过"},
                            {"id": "pi2", "title": "收尾", "criteria": "可复现"}])
    stages = _stages()
    stages[0]["scope_paths"] = ["src/calc.py"]
    await svc.plan_stages("t1", stages)
    await svc.submit_artifact_async(
        "t1", "st1", ref="artifact://calc/no-commit", summary="self reported",
        actor_session_id="s1", request_review=True, intent_ref=_trigger_ref(svc, "st1"),
        changed_paths=["src/calc.py"],
    )
    causal_slice = svc.build_causal_slice("t1", "st1", 1)
    assert causal_slice["artifact"]["changed_paths"] == []
    assert causal_slice["artifact"]["declared_changed_paths"] == ["src/calc.py"]
    assert causal_slice["artifact"]["changed_paths_source"] != "git_diff"
    causal = evaluate_causal_consistency(causal_slice, _causal(True))
    within = {c["name"]: c for c in causal["checks"]}["within_scope"]
    assert within["ok"] is False and "commit diff" in within["detail"]


@pytest.mark.asyncio
async def test_producer_cannot_be_verifier_and_config_rejected(tmp_path: Path):
    repo, svc, _, _, ws = _setup(tmp_path, with_workspace=True)
    svc.set_baseline("t1", [{"id": "pi1", "title": "实现", "criteria": "单测通过"},
                            {"id": "pi2", "title": "收尾", "criteria": "可复现"}])
    bad = _stages()
    bad[0]["reviewer_session_id"] = "s1"
    with pytest.raises(PlanningError, match="不能是同一会话"):
        await svc.plan_stages("t1", bad)

    await svc.plan_stages("t1", _stages())
    await svc.submit_artifact_async(
        "t1", "st1", ref="artifact://st1/v1", summary="done", actor_session_id="s1",
        request_review=True, intent_ref=_trigger_ref(svc, "st1"),
    )
    with pytest.raises(PlanningError, match="producer 不能作为本阶段 verifier"):
        await svc.report_verification_async(
            "t1", "st1", 1, requested_decision="pass", summary="self verify",
            checks=[{"name": "test", "cmd": "python -m pytest -q", "exit_code": 0}],
            causal_consistency=_causal(True), actor_session_id="s1",
        )


@pytest.mark.asyncio
async def test_bound_verifier_report_rejects_stale_revision_and_identity(tmp_path: Path):
    repo, svc, _, _, ws = _setup(tmp_path, with_workspace=True)
    svc.set_baseline("t1", [{"id": "pi1", "title": "实现", "criteria": "单测通过"}])
    await svc.plan_stages("t1", _stages())
    await svc.submit_artifact_async(
        "t1", "st1", ref="artifact://st1/v1", summary="done", actor_session_id="s1",
        request_review=True, intent_ref=_trigger_ref(svc, "st1"),
    )

    with pytest.raises(RevisionLockError, match="验证修订号过期"):
        svc.report_verification(
            "t1", "st1", 2, requested_decision="pass", summary="stale revision",
            checks=[], causal_consistency=_causal(True), actor_session_id="s2",
        )

    identity = ExecutionIdentity(
        agent_id="s2", session_id="s2", run_id="turn-old", task_id="t1",
        stage_id="st2", assignment_id="assign-old", attempt_id="turn-old",
        turn_id="turn-old", revision=1, policy_hash="policy-hash",
    )
    token = bind_execution_identity(identity)
    try:
        with pytest.raises(StageStateError, match="当前执行阶段 st2"):
            svc.report_verification(
                "t1", "st1", 1, requested_decision="pass", summary="wrong stage",
                checks=[], causal_consistency=_causal(True), actor_session_id="s2",
            )

        same_stage = dataclasses.replace(identity, stage_id="st1")
        token = bind_execution_identity(same_stage)
        with pytest.raises(StageStateError, match="当前执行会话 s2"):
            svc.report_verification(
                "t1", "st1", 1, requested_decision="pass", summary="wrong session",
                checks=[], causal_consistency=_causal(True), actor_session_id="s1",
            )
    finally:
        reset_execution_identity(token)


@pytest.mark.asyncio
async def test_causal_reject_not_constrained_by_failed_rule(tmp_path: Path):
    repo, svc, _, _, ws = _setup(tmp_path, with_workspace=True)
    svc.set_baseline("t1", [{"id": "pi1", "title": "实现", "criteria": "单测通过"},
                            {"id": "pi2", "title": "收尾", "criteria": "可复现"}])
    await svc.plan_stages("t1", _stages())
    await svc.submit_artifact_async(
        "t1", "st1", ref="artifact://st1/v1", summary="bad", actor_session_id="s1",
        request_review=True, intent_ref="wrong",
    )
    deps = _deps(tmp_path, svc, ws, checks=[{
        "name": "test", "cmd": "python -m pytest -q", "exit_code": 0, "summary": "passed", "evidence": "",
    }])
    out = json.loads(await report_verification(
        SimpleNamespace(deps=deps), "reject", summary="wrong direction", replan=True,
        causal_consistency=_causal(True),
    ))
    assert out["status"] == "success" and out["decision"] == "reject"
    assert out["causal_passed"] is False
    assert any(e["kind"] == "stage.escalated" for e in svc.list_stage_events("t1"))


def test_stage_roles_policy_rejects_producer_audit_overlap_and_allows_reviewer_verifier():
    assert validate_stage_roles_policy({"role": "producer"}) is None
    assert validate_stage_roles_policy({"role": "verifier"}) is None
    # reviewer 与 verifier 是同一审阅 mode 的别名/组合，同属非 producer 审阅侧，允许。
    assert validate_stage_roles_policy({"roles": ["reviewer", "verifier"]}) is None
    for conflict in (
        {"role": "producer", "default": "reviewer"},
        {"roles": ["producer", "verifier"]},
        {"roles": ["producer", "auditor"]},
    ):
        error = validate_stage_roles_policy(conflict)
        assert error and "producer" in error


def test_group_ops_set_member_policy_rejects_stage_role_conflict(tmp_path: Path):
    repo, *_ = _setup(tmp_path)
    repo.groups.create(AgentGroup(id="g1", name="G"))
    for i, sid in enumerate(("s1", "s2"), start=1):
        repo.groups.add_member("g1", sid, "member", i)
    from agent_workbench.runtime.group_ops import GroupOpsMixin

    class _Ops(GroupOpsMixin):
        pass

    ops = _Ops()
    ops.repo = repo
    ops.event_bus = SimpleNamespace(emit=lambda *args, **kwargs: None)
    with pytest.raises(ValueError, match="producer"):
        ops.set_member_policy("g1", "s1", stage_roles={"role": "producer", "default": "verifier"})
    # 合法角色仍可写入
    policy = ops.set_member_policy("g1", "s1", stage_roles={"role": "reviewer"})
    assert policy["stage_roles"]["role"] == "reviewer"
    assert ops.set_member_policy("g1", "s2", stage_roles={"role": "verifier", "roles": ["verifier"]})["stage_roles"]["role"] == "verifier"


def test_causal_within_scope_distinguishes_verified_empty_commit_from_unresolvable_diff(tmp_path: Path):
    """合法空提交：commit 可解析且 git diff 成功为空 → within_scope 通过且标记 empty_diff；
    不可解析 commit / 算不出 diff 仍 fail-closed。"""
    ws = tmp_path / "ws-empty"
    ws.mkdir(parents=True, exist_ok=True)
    _git(ws, "init")
    empty_sha = _git_commit(ws, {}, "empty commit")
    base_slice = {
        "stage_id": "st1", "revision": 1, "scope_paths": ["src/calc.py"],
        "artifact": {
            "event_id": "evt_art", "revision": 1, "ref": "artifact://empty",
            "commit_sha": empty_sha, "intent_ref": "sevt_unlock_1",
            "changed_paths": [], "changed_paths_error": "", "changed_paths_source": "git_diff",
            "changed_paths_empty": True, "declared_changed_paths": [],
        },
        "trigger": {"event_id": "sevt_unlock_1", "kind": "rework.requested", "seq": 1},
        "allowed_intent_refs": ["sevt_unlock_1"], "artifact_history": [],
        "last_reject": None, "last_unlock": {"seq": 1, "kind": "rework.requested"},
    }
    causal = evaluate_causal_consistency(base_slice, _causal(True))
    by_name = {c["name"]: c for c in causal["checks"]}
    within = by_name["within_scope"]
    assert within["ok"] is True and within["evidence"]["empty_diff"] is True
    assert "空提交" in within["detail"]
    # 空提交不再能靠 LLM 放行：substantive_change 规则强制失败，pass 必须降级 rework
    assert by_name["substantive_change"]["ok"] is False
    assert by_name["substantive_change"]["source"] == "rule"
    assert causal["passed"] is False and "substantive_change" in causal["failed_checks"]
    suggestions = build_causal_suggestions(causal)
    assert any("substantive_change" in s["failed_criteria"] for s in suggestions)

    # 显式 no-diff 审核/确认阶段（substantive_change_required=false）可合法空提交通过因果规则
    exempt_slice = json.loads(json.dumps(base_slice))
    exempt_slice["substantive_change_required"] = False
    exempt = evaluate_causal_consistency(exempt_slice, _causal(True))
    exempt_by_name = {c["name"]: c for c in exempt["checks"]}
    assert exempt["passed"] is True
    assert exempt["substantive_change_required"] is False
    assert exempt_by_name["substantive_change"]["ok"] is True
    assert exempt_by_name["substantive_change"]["evidence"]["required"] is False
    assert exempt_by_name["substantive_change"]["evidence"]["empty_diff"] is True
    assert "substantive_change_required=false" in render_causal_context(exempt_slice)

    # 不可解析/缺失 commit 仍 fail closed
    bad = json.loads(json.dumps(base_slice))
    bad["artifact"].update({
        "commit_sha": None, "changed_paths_empty": False, "changed_paths_error": "commit_sha 格式非法",
    })
    bad_causal = evaluate_causal_consistency(bad, _causal(True))
    bad_by_name = {c["name"]: c for c in bad_causal["checks"]}
    assert bad_by_name["within_scope"]["ok"] is False
    assert bad_by_name["within_scope"]["evidence"]["empty_diff"] is False
    assert bad_by_name["substantive_change"]["ok"] is False

    # _git_changed_paths 对真实空提交返回 ([] , "", True)，对非法 sha 返回 error+False
    repo2, svc2, *_ = _setup(tmp_path, with_workspace=True)
    paths, error, verified_empty = svc2._git_changed_paths(empty_sha, ws)
    assert paths == [] and error == "" and verified_empty is True
    paths2, error2, verified_empty2 = svc2._git_changed_paths("deadbeef" * 5, ws)
    assert paths2 == [] and error2 and verified_empty2 is False
    paths3, error3, verified_empty3 = svc2._git_changed_paths("bad sha", ws)
    assert paths3 == [] and "格式非法" in error3 and verified_empty3 is False


@pytest.mark.asyncio
async def test_plan_stages_from_baseline_no_diff_plan_item_ids_sets_stage_exemption(tmp_path: Path):
    repo, svc, *_ = _setup(tmp_path)
    svc.set_baseline("t1", [{"id": "pi1", "title": "确认需求", "criteria": "确认理解正确"},
                             {"id": "pi2", "title": "实现", "criteria": "单测通过"}])
    await svc.plan_stages_from_baseline("t1", reviewer_session_id="s2", no_diff_plan_item_ids=["pi1"])
    planned = [e for e in svc.list_stage_events("t1") if e["kind"] == "stage.planned"][-1]
    by_item = {s["plan_item_id"]: s for s in planned["payload"]["stages"]}
    assert by_item["pi1"]["substantive_change_required"] is False
    assert by_item["pi2"]["substantive_change_required"] is True
    sync_by_item = {s.get("plan_item_id"): s for s in svc.get_stage_sync("t1")["stages"]}
    assert sync_by_item["pi1"]["substantive_change_required"] is False
    assert sync_by_item["pi2"]["substantive_change_required"] is True


@pytest.mark.asyncio
async def test_stage_role_membership_reference_integrity_shared_across_plan_paths(tmp_path: Path):
    """reviewer_session_id 必须存在且属于本任务/群组；两条写入路径共用同一校验。"""
    repo, svc, _, _, ws = _setup(tmp_path, with_workspace=True)
    model = repo.models.get("m1")
    repo.sessions.create(Session(
        id="s_out", name="outsider", model_config_id=model.id,
        model_snapshot=model.snapshot(), workspace_path=str(ws),
        permissions={"read": True, "write": False, "terminal": False},
    ))
    svc.set_baseline("t1", [{"id": "pi1", "title": "实现", "criteria": "单测通过"}])

    bad = _stages()
    bad[0]["reviewer_session_id"] = "s_out"
    with pytest.raises(PlanningError, match="不存在或不属于本任务/群组"):
        await svc.plan_stages("t1", bad)
    bad2 = _stages()
    bad2[0]["reviewer_session_id"] = "s_missing"
    with pytest.raises(PlanningError, match="不存在或不属于本任务/群组"):
        await svc.plan_stages("t1", bad2)

    # plan_stages_from_baseline 同样在配置阶段拒绝任务外/不存在的会话
    with pytest.raises(PlanningError, match="不存在或不属于本任务/群组"):
        await svc.plan_stages_from_baseline("t1", reviewer_session_id="s_out")
    with pytest.raises(PlanningError, match="不存在或不属于本任务/群组"):
        await svc.plan_stages_from_baseline("t1", reviewer_session_id="s_missing")
    # 合法任务内会话仍可生成（证明校验没有误伤正常路径）
    ok = await svc.plan_stages_from_baseline("t1")
    assert ok["events"][0]["kind"] == "stage.planned"


def test_scan_conflicts_script_detects_legacy_producer_verifier(tmp_path: Path):
    import sqlite3
    import subprocess
    import sys

    repo, *_ = _setup(tmp_path)
    db_path = tmp_path / "verifier.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO stage_projection (stage_id, task_id, seq, title, status, "
            "producer_session_id, reviewer_session_id, updated_at) "
            "VALUES ('st_old', 't1', 1, 'legacy', 'passed', 's1', 's1', '2026-12-22T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO verification_reports (id, task_id, stage_id, revision, decision, "
            "requested_decision, objective_passed, summary, checks_json, suggestions_json, "
            "replay_json, report_json, actor_session_id, created_at) "
            "VALUES ('vr1', 't1', 'st_old', 1, 'pass', 'pass', 1, 'self', '[]', '[]', '{}', '{}', 's1', '2026-12-22T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO verification_reports (id, task_id, stage_id, revision, decision, "
            "requested_decision, objective_passed, summary, checks_json, suggestions_json, "
            "replay_json, report_json, actor_session_id, created_at) "
            "VALUES ('vr_missing', 't1', 'st_old', 2, 'pass', 'pass', 1, 'legacy no actor', '[]', '[]', '{}', '{}', NULL, '2026-12-22T00:00:00Z')"
        )
        conn.commit()
    finally:
        conn.close()
    script = Path(__file__).resolve().parents[1] / "scripts" / "scan_producer_reviewer_conflicts.py"
    proc = subprocess.run(
        [sys.executable, str(script), "--db", str(db_path), "--json", "--fail-on-conflicts"],
        capture_output=True, text=True, encoding="utf-8",
    )
    assert proc.returncode == 1, proc.stderr
    data = json.loads(proc.stdout)
    assert data["conflicts"] >= 2
    kinds = {item["kind"] for item in data["items"]}
    assert "producer=reviewer/verifier_config" in kinds
    assert "producer=verifier_report_actor" in kinds
    assert "verifier_actor_missing" in kinds
    missing = [i for i in data["items"] if i["kind"] == "verifier_actor_missing"][0]
    assert missing["legacy_passed"] is True
    assert missing["gate_reason_code"] == "verifier_actor_missing"
    legacy = [i for i in data["items"] if i["kind"] == "producer=verifier_report_actor"][0]
    assert legacy["legacy_passed"] is True
    assert legacy["gate_reason_code"] == "producer_equals_verifier_legacy"


def test_baseline_integrity_hashes_reviewed_commit_not_workspace(tmp_path: Path):
    ws = tmp_path / "repo"
    ws.mkdir()
    _git(ws, "init")
    base = _git_commit(
        ws, {"tests/baseline/test_base.py": "def test_ok():\n    assert True\n"}, "base",
    )
    locked = {
        "stage_id": "st1", "paths": ["tests/baseline"],
        "hashes": hash_baseline_paths(ws, ["tests/baseline"]),
    }
    # 工作区被 producer 后续改动污染后，按 commit 校验仍然看被审 commit 的内容。
    (ws / "tests" / "baseline" / "test_base.py").write_text("def test_ok():\n    assert False\n", encoding="utf-8")
    assert baseline_integrity_check(locked, ws, commit_sha=base)["exit_code"] == 0
    assert baseline_integrity_check(locked, ws)["exit_code"] == 1
    # 如果被审 commit 本身改了基线测试，按 commit 校验必须失败。
    tampered = _git_commit(
        ws, {"tests/baseline/test_base.py": "def test_ok():\n    assert False\n"}, "tamper baseline",
    )
    check = baseline_integrity_check(locked, ws, commit_sha=tampered)
    assert check["exit_code"] == 1 and check["hash_source"] == "commit"
    assert "tests/baseline/test_base.py" in check["changed_files"]


@pytest.mark.asyncio
async def test_run_verification_fail_closed_until_workspace_at_reviewed_commit(tmp_path: Path):
    ws = tmp_path / "repo"
    ws.mkdir()
    _git(ws, "init")
    commit = _git_commit(ws, {"app.py": "x = 1\n"}, "impl")
    fake = _FakeWorkspace(exit_code=0, stdout="1 passed")
    deps = SessionDeps(
        session_id="s2", session_name="verifier", workspace_root=ws,
        permissions={"read": True}, attachments_dir=tmp_path / "a",
        verifier_mode=True, verifier_commit_sha=commit,
    )
    ok = json.loads(await run_verification(
        SimpleNamespace(deps=deps, workspace=fake), kind="test", command="pytest -q",
    ))
    assert ok["status"] == "success" and ok["passed"] is True
    assert ok["verified_commit"] == commit and ok["workspace_head_at_verify"] == commit
    assert ok["dirty"] is False and ok["verification_binding"] == "commit"

    # dirty 工作区（跟踪文件被改未提交）必须 fail-closed，不能假装测的是 commit。
    (ws / "app.py").write_text("x = 2\n", encoding="utf-8")
    dirty = json.loads(await run_verification(
        SimpleNamespace(deps=deps, workspace=fake), kind="test", command="pytest -q",
    ))
    assert dirty["error_code"] == "VERIFIER_WORKSPACE_NOT_AT_COMMIT" and dirty["dirty"] is True
    assert len(fake.commands) == 1  # 被拒时不应执行命令

    _git(ws, "add", "-A")
    _git(ws, "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-m", "r2")
    moved = json.loads(await run_verification(
        SimpleNamespace(deps=deps, workspace=fake), kind="test", command="pytest -q",
    ))
    assert moved["error_code"] == "VERIFIER_WORKSPACE_NOT_AT_COMMIT"
    assert moved["workspace_head_at_verify"] != commit
    assert len(fake.commands) == 1


@pytest.mark.asyncio
async def test_report_verification_binds_commit_and_records_workspace_state(tmp_path: Path):
    repo, svc, _, _, ws = _setup(tmp_path, with_workspace=True)
    _git(ws, "init")
    base = _git_commit(ws, {}, "base")
    svc.set_baseline("t1", [{"id": "pi1", "title": "实现", "criteria": "单测通过"},
                            {"id": "pi2", "title": "收尾", "criteria": "可复现"}])
    await svc.plan_stages("t1", _stages())
    commit = _git_commit(ws, {"src/app.py": "def ok():\n    return True\n"}, "impl")
    await svc.submit_artifact_async(
        "t1", "st1", ref="artifact://st1/v1", commit_sha=commit, summary="v1",
        actor_session_id="s1", request_review=True, intent_ref=_trigger_ref(svc, "st1"),
    )
    # 不显式传 verifier_commit_sha：应从 causal slice 的 artifact.commit_sha 解析。
    deps = _deps(tmp_path, svc, ws, checks=[{
        "name": "test", "cmd": "python -m pytest -q", "exit_code": 0,
        "summary": "3 passed", "evidence": "",
    }])
    deps.verifier_baseline_commit = base
    out = json.loads(await report_verification(
        SimpleNamespace(deps=deps), "pass", summary="green", causal_consistency=_causal(),
    ))
    assert out["status"] == "success" and out["decision"] == "pass", out
    report = out["report"]
    assert report["replay"]["commit"] == commit
    assert report["replay"]["baseline_commit"] == base
    assert report["replay"]["verified_commit"] == commit
    assert report["replay"]["workspace_head_at_verify"] == commit
    assert report["replay"]["dirty"] is False
    assert report["verified_commit"] == commit and report["dirty"] is False
    baseline_check = next(c for c in report["checks"] if c["name"] == "baseline_tests")
    assert baseline_check["hash_source"] == "commit" and baseline_check["exit_code"] == 0

    # 检测到 HEAD 不等于被审 commit 时，report 入口 fail-closed。
    repo2, svc2, _, _, ws2 = _setup(tmp_path / "second")
    _git(ws2, "init")
    c1 = _git_commit(ws2, {}, "base")
    svc2.set_baseline("t1", [{"id": "pi1", "title": "实现", "criteria": "单测通过"}])
    await svc2.plan_stages("t1", _stages()[:1])
    await svc2.submit_artifact_async(
        "t1", "st1", ref="artifact://st1/v1", commit_sha=c1, summary="v1",
        actor_session_id="s1", request_review=True, intent_ref=_trigger_ref(svc2, "st1"),
    )
    deps2 = _deps(tmp_path / "second", svc2, ws2, checks=[{
        "name": "test", "cmd": "python -m pytest -q", "exit_code": 0, "summary": "ok", "evidence": "",
    }])
    deps2.verifier_commit_sha = "deadbeef" * 5
    rejected = json.loads(await report_verification(
        SimpleNamespace(deps=deps2), "pass", summary="green", causal_consistency=_causal(),
    ))
    assert rejected["error_code"] == "VERIFIER_WORKSPACE_NOT_AT_COMMIT"


def test_baseline_hash_autocrlf_bridge_only_bridges_line_endings(tmp_path: Path):
    """锁定哈希来自 CRLF 工作区、commit blob 为 LF 时行尾桥接通过；正文篡改必须失败。"""
    ws = tmp_path / "repo"
    ws.mkdir()
    _git(ws, "init")
    baseline_file = ws / "tests" / "baseline" / "test_base.py"
    baseline_file.parent.mkdir(parents=True)
    baseline_file.write_bytes(b"def test_ok():\r\n    assert True\r\n")
    locked = {
        "stage_id": "st1", "paths": ["tests/baseline"],
        "hashes": hash_baseline_paths(ws, ["tests/baseline"]),
    }
    # commit 里存 LF blob（git add 不做 CRLF 转换）
    baseline_file.write_bytes(b"def test_ok():\n    assert True\n")
    _git(ws, "-c", "core.autocrlf=false", "add", "-A")
    _git(ws, "-c", "core.autocrlf=false", "-c", "user.name=test", "-c", "user.email=test@example.com",
         "commit", "-m", "lf blob")
    lf_commit = _git(ws, "rev-parse", "HEAD")
    ok = baseline_integrity_check(locked, ws, commit_sha=lf_commit)
    assert ok["exit_code"] == 0 and ok["hash_source"] == "commit"

    # 只改一个断言（即使仍是 LF/CRLF 行尾）也不能被兼容逻辑吞掉。
    baseline_file.write_bytes(b"def test_ok():\n    assert False\n")
    _git(ws, "-c", "core.autocrlf=false", "add", "-A")
    _git(ws, "-c", "core.autocrlf=false", "-c", "user.name=test", "-c", "user.email=test@example.com",
         "commit", "-m", "tamper content")
    tampered_commit = _git(ws, "rev-parse", "HEAD")
    bad = baseline_integrity_check(locked, ws, commit_sha=tampered_commit)
    assert bad["exit_code"] == 1
    assert "tests/baseline/test_base.py" in bad["changed_files"]


@pytest.mark.asyncio
async def test_verifier_guard_rejects_missing_commit_and_ignores_untracked(tmp_path: Path):
    ws = tmp_path / "repo"
    ws.mkdir()
    _git(ws, "init")
    commit = _git_commit(ws, {"app.py": "x = 1\n"}, "impl")
    fake = _FakeWorkspace(exit_code=0, stdout="1 passed")
    # 未绑定 commit（缺失 commit_sha）直接 fail-closed，不能退回旧行为 pass。
    no_commit_deps = SessionDeps(
        session_id="s2", session_name="verifier", workspace_root=ws,
        permissions={"read": True}, attachments_dir=tmp_path / "a",
        verifier_mode=True, verifier_commit_sha=None,
    )
    rejected = json.loads(await run_verification(
        SimpleNamespace(deps=no_commit_deps, workspace=fake), kind="test", command="pytest -q",
    ))
    assert rejected["error_code"] == "VERIFIER_WORKSPACE_NOT_AT_COMMIT"
    assert rejected["expected_commit"] is None
    assert fake.commands == []

    # untracked 调试文件不参与 dirty 判定；测试仍绑定原 commit。
    (ws / "debug.log").write_text("untracked", encoding="utf-8")
    deps = SessionDeps(
        session_id="s2", session_name="verifier", workspace_root=ws,
        permissions={"read": True}, attachments_dir=tmp_path / "a",
        verifier_mode=True, verifier_commit_sha=commit,
    )
    ok = json.loads(await run_verification(
        SimpleNamespace(deps=deps, workspace=fake), kind="test", command="pytest -q",
    ))
    assert ok["status"] == "success" and ok["passed"] is True
    assert ok["dirty"] is False and ok["verification_binding"] == "commit"
    assert fake.commands == ["pytest -q"]


@pytest.mark.asyncio
async def test_service_rejects_explicit_unbound_pass_for_substantive_stage(tmp_path: Path):
    repo, svc, _, _, ws = _setup(tmp_path, with_workspace=True)
    svc.set_baseline("t1", [{"id": "pi1", "title": "实现", "criteria": "单测通过"}])
    await svc.plan_stages("t1", _stages()[:1])
    commit = _git_commit(ws, {"src/app.py": "def ok():\n    return True\n"}, "impl")
    await svc.submit_artifact_async(
        "t1", "st1", ref="artifact://st1/v1", commit_sha=commit, summary="v1",
        actor_session_id="s1", request_review=True, intent_ref=_trigger_ref(svc, "st1"),
    )
    with pytest.raises(PlanningError, match="verification_binding=unbound"):
        await svc.report_verification_async(
            "t1", "st1", 1, requested_decision="pass", summary="green",
            checks=[{"name": "test", "cmd": "python -m pytest -q", "exit_code": 0, "summary": "ok", "evidence": ""}],
            replay={"verification_binding": "unbound"},
            causal_consistency=_causal(), actor_session_id="s2",
        )