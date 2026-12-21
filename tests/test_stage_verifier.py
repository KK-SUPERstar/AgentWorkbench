"""Verifier（reviewer 角色专门化）四道关：只读隔离、客观优先、基线防篡改、可复现报告与 stage gate 接线。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_workbench.domain.entities import AgentGroup, ModelConfig, Session, Task
from agent_workbench.runtime.task_planning import PlanningError, TaskPlanningService
from agent_workbench.runtime.verification import (
    baseline_integrity_check,
    enforce_objective_verdict,
    hash_baseline_paths,
    resolve_verifier_stage,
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
    return SessionDeps(
        session_id="s2", session_name="verifier", workspace_root=workspace,
        permissions={"read": True, "write": False, "terminal": False},
        attachments_dir=tmp_path / "attachments",
        planning=svc, planning_task_id="t1",
        verifier_mode=True, verifier_stage_id="st1", verifier_revision=revision,
        verifier_checks=checks if checks is not None else [],
    )


def _suggestion() -> dict[str, str]:
    return {
        "failed_criteria": "单测通过",
        "reason": "test_calc failed",
        "expected_change": "修复 calc 并补边界用例",
        "scope_limit": "仅 src/calc.py 与 tests/test_calc.py",
    }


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
                      "propose_plan_update", "submit_stage_artifact", "request_stage_review", "ask_user"):
        assert forbidden not in names
    normal = {s.name for s in registry.for_session(
        session=session, workspace=tmp_path, collaboration_mode=None, planning_mode=True,
    )}
    assert "report_verification" not in normal and "run_verification" not in normal

    deps = SessionDeps(
        session_id="s2", session_name="v", workspace_root=tmp_path,
        permissions={"read": True}, attachments_dir=tmp_path / "a", verifier_mode=True,
    )
    fake = _FakeWorkspace(exit_code=0, stdout="3 passed")
    out = json.loads(await run_verification(
        SimpleNamespace(deps=deps, workspace=fake), kind="lint", command="python -m ruff check .",
    ))
    assert out["passed"] is True and fake.commands == ["python -m ruff check ."]
    assert deps.verifier_checks and deps.verifier_checks[-1]["exit_code"] == 0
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
    ))
    assert no_sugg["status"] == "error"
    # 带 suggestions：pass 被强制降级为 rework，并驱动 rework 投递注入建议
    deps = _deps(tmp_path, svc, ws, checks=[{
        "name": "test", "cmd": "python -m pytest -q", "exit_code": 1,
        "summary": "1 failed", "evidence": "artifact://run/1",
    }])
    out = json.loads(await report_verification(
        SimpleNamespace(deps=deps), "pass", summary="LLM thought ok", suggestions=[_suggestion()],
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
    )
    deps2 = _deps(tmp_path, svc, ws, checks=[{
        "name": "test", "cmd": "python -m pytest -q", "exit_code": 1, "summary": "still failed", "evidence": "",
    }], revision=2)
    esc = json.loads(await report_verification(
        SimpleNamespace(deps=deps2), "rework", summary="still bad", suggestions=[_suggestion()],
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
    )
    # 超时无 suggestions 的 rework 被拒；全绿 pass 解锁 st2
    deps = _deps(tmp_path, svc, ws, checks=[{
        "name": "test", "cmd": "python -m pytest -q", "exit_code": 0, "summary": "3 passed", "evidence": "artifact://run/2",
    }])
    out = json.loads(await report_verification(
        SimpleNamespace(deps=deps), "pass", summary="all green",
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
    )
    (ws / "tests" / "baseline" / "test_base.py").write_text("def test_ok():\n    pass  # tampered\n", encoding="utf-8")
    deps2 = SessionDeps(
        session_id="s2", session_name="verifier", workspace_root=ws,
        permissions={"read": True}, attachments_dir=tmp_path / "a",
        planning=svc, planning_task_id="t1",
        verifier_mode=True, verifier_stage_id="st2", verifier_revision=1,
        verifier_checks=[{"name": "test", "cmd": "python -m pytest -q", "exit_code": 0, "summary": "passed", "evidence": ""}],
    )
    tampered = json.loads(await report_verification(
        SimpleNamespace(deps=deps2), "pass", summary="green but tampered", suggestions=[_suggestion()],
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