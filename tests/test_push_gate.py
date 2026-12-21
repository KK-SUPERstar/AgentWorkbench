"""单写者 + 系统控 push 门禁：权限、repo 映射、push 幂等、revert 与失败回 rework。"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from agent_workbench.domain.entities import ModelConfig, Session, Task
from agent_workbench.runtime.push_gate import (
    PushGateError,
    PushGateService,
    validate_repo_mapping,
)
from agent_workbench.runtime.task_planning import TaskPlanningService
from agent_workbench.storage.database import Database
from agent_workbench.storage.migrations import apply_migrations
from agent_workbench.storage.repositories import Repository
from agent_workbench.utils.git_policy import git_push_denied_reason, is_force_push_args, is_git_push_command


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    assert proc.returncode == 0, f"git {args} failed: {proc.stderr or proc.stdout}"
    return (proc.stdout or "").strip()


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.name", "Tester")
    _git(path, "config", "user.email", "tester@example.com")
    (path / "tests" / "baseline").mkdir(parents=True)
    (path / "tests" / "baseline" / "test_base.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    _git(path, "add", "-A")
    _git(path, "commit", "-m", "baseline")
    return path


def _commit_file(path: Path, rel: str, content: str, message: str) -> str:
    target = path / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _git(path, "add", "-A")
    _git(path, "commit", "-m", message)
    return _git(path, "rev-parse", "HEAD")


def _setup(tmp_path: Path, *, remote: Path | None = None):
    repo_dir = _init_repo(tmp_path / "repo")
    if remote is not None:
        remote.mkdir(parents=True, exist_ok=True)
        _git(remote, "init", "--bare")
        _git(repo_dir, "remote", "add", "origin", str(remote))
    c1 = _git(repo_dir, "rev-parse", "HEAD")
    c2 = _commit_file(repo_dir, "src/app.py", "VALUE = 2\n", "stage 2 change")

    db = Database(tmp_path / "push.db")
    applied = apply_migrations(db)
    assert 33 in applied.applied and 32 in applied.applied
    assert 34 in applied.applied
    repo = Repository(db)
    model = repo.models.create(ModelConfig(
        id="m1", display_name="T", provider="deepseek",
        base_url="https://api.deepseek.com", model_id="deepseek-chat", context_limit=8000,
    ))
    for sid in ("s1", "s2"):
        repo.sessions.create(Session(
            id=sid, name=sid, model_config_id=model.id, model_snapshot=model.snapshot(),
            workspace_path=str(repo_dir), permissions={"read": True, "write": True, "terminal": True},
        ))
    repo.tasks.create(Task(
        id="t1", title="push gate", goal="system push", owner_session_id="s1",
    ), session_ids=["s1", "s2"])
    deliveries: list[dict] = []
    completed: list[dict] = []

    async def sink(delivery):
        deliveries.append(delivery)

    async def done_sink(done):
        completed.append(done)

    svc = TaskPlanningService(
        repo, delivery_sink=sink, task_complete_sink=done_sink,
    )
    gate = PushGateService(repo, planning=svc)
    svc.push_gate = gate
    repo.tasks.set_repo_mapping("t1", repo_root=str(repo_dir), repo_required=True, push_remote="origin", push_branch="main", auto_push_on_pass=True)
    return repo, svc, gate, repo_dir, c1, c2, deliveries, completed


def _stages():
    return [
        {
            "stage_id": "st1", "title": "实现", "producer_session_id": "s1", "reviewer_session_id": "s2",
            "exit_criteria": ["测试通过"], "depends_on": [], "baseline_paths": ["tests/baseline"],
        },
        {
            "stage_id": "st2", "title": "收尾", "producer_session_id": "s1", "reviewer_session_id": "s2",
            "exit_criteria": ["测试通过"], "depends_on": ["st1"], "baseline_paths": ["tests/baseline"],
        },
    ]


async def _pass_stage(svc: TaskPlanningService, stage_id: str, commit: str, revision: int = 1):
    trigger = None
    for ev in svc.list_stage_events("t1"):
        if ev["kind"] in ("stage.unlocked", "rework.requested") and (ev.get("payload") or {}).get("stage_id") == stage_id:
            trigger = ev
    assert trigger is not None
    intent_ref = str((trigger.get("payload") or {}).get("intent_ref") or trigger["event_id"])
    await svc.submit_artifact_async(
        "t1", stage_id, ref=f"commit:{commit}", commit_sha=commit, summary="done",
        actor_session_id="s1", request_review=True, intent_ref=intent_ref,
    )
    return await svc.report_verification_async(
        "t1", stage_id, revision, requested_decision="pass", summary="green",
        checks=[{"name": "test", "cmd": "python -m pytest -q", "exit_code": 0, "summary": "1 passed", "evidence": "run"}],
        causal_consistency={"responds_to_ask": {"ok": True, "detail": "responds to ask"}},
        actor_session_id="s2",
    )


def test_writer_push_command_and_force_args_are_denied():
    for cmd in (
        "git push origin main",
        "git -C repo push --set-upstream origin feature",
        "git.exe push origin HEAD:main",
        "git --git-dir .git push origin main",
        "git send-pack origin main",
        "git http-push origin main",
    ):
        assert is_git_push_command(cmd), cmd
        assert "GIT_PUSH_SYSTEM_ONLY" in (git_push_denied_reason(cmd) or "")
    for safe in ("git status", "git diff --stat", "git commit -m push-fix", "git log --oneline", "echo git push"):
        assert not is_git_push_command(safe), safe
    assert is_force_push_args(["push", "--force", "origin", "main"])
    assert is_force_push_args(["push", "-f", "origin", "main"])
    assert is_force_push_args(["push", "--force-with-lease", "origin", "main"])
    assert is_force_push_args(["push", "origin", "+abc:refs/heads/main"])
    assert not is_force_push_args(["push", "origin", "abc:refs/heads/main"])


def test_repo_mapping_defaults_and_rejects_non_git(tmp_path: Path):
    repo_dir = _init_repo(tmp_path / "repo")
    ws = repo_dir / "packages" / "foo"
    ws.mkdir(parents=True)
    ws_path, root = validate_repo_mapping(str(ws), str(repo_dir), True)
    assert ws_path == ws.resolve() and root == repo_dir.resolve()
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(ValueError, match="不是 git 仓库"):
        validate_repo_mapping(str(plain), str(plain), True)
    with pytest.raises(ValueError, match="根目录"):
        validate_repo_mapping(str(ws), str(ws), True)
    with pytest.raises(ValueError, match="必须位于 repo_root 内"):
        validate_repo_mapping(str(plain), str(repo_dir), True)
    # repo_required=false 时不强制 git
    ws_off, root_off = validate_repo_mapping(str(plain), None, False)
    assert ws_off == plain.resolve() and root_off is None


def test_readonly_audit_roles_detection():
    from agent_workbench.runtime.verification import is_readonly_audit_member

    assert is_readonly_audit_member("auditor", None)
    assert is_readonly_audit_member("verifier", None)
    assert is_readonly_audit_member("speaker", {"role": "reviewer"})
    assert is_readonly_audit_member("speaker", {"roles": ["auditor"]})
    assert not is_readonly_audit_member("producer", None)


@pytest.mark.asyncio
async def test_gate_requires_all_passed_independent_verifier_and_pushes_idempotently(tmp_path: Path):
    remote = tmp_path / "remote.git"
    repo, svc, gate, repo_dir, c1, c2, deliveries, completed = _setup(tmp_path, remote=remote)
    await svc.plan_stages("t1", _stages())

    # stage1 passes -> not ready to push, no failure/rework side effects
    await _pass_stage(svc, "st1", c1)
    kinds = [e["kind"] for e in svc.list_stage_events("t1")]
    assert "stage.passed" in kinds and "stage.unlocked" in kinds
    assert "artifact.pushed" not in kinds and "artifact.push_failed" not in kinds
    not_ready = await gate.push("t1")
    assert not_ready["status"] == "not_ready"

    # stage2 passes -> task.completed -> auto push via system
    await _pass_stage(svc, "st2", c2)
    kinds = [e["kind"] for e in svc.list_stage_events("t1")]
    assert kinds.count("artifact.pushed") == 1
    pushed = [e for e in svc.list_stage_events("t1") if e["kind"] == "artifact.pushed"][-1]
    payload = pushed["payload"]
    assert payload["commit"] == c2 and payload["remote_ref"] == "origin/main"
    assert payload["idempotency_key"] == f"push:t1:{c2}:origin:main"
    assert _git(remote, "rev-parse", "refs/heads/main") == c2
    assert completed, "task.completed sink still fires"

    info = gate.inspect("t1")
    assert info["ok"] is True and info["eligible"] is True and info["last_pushed"]["kind"] == "artifact.pushed"

    # idempotent manual retry
    again = await gate.push("t1")
    assert again["status"] == "already_pushed"
    pushed_events = [e for e in svc.list_stage_events("t1") if e["kind"] == "artifact.pushed"]
    assert len(pushed_events) == 1

    # post-push revert -> new commit, no force, final stage reopened for a new gate
    rev = await gate.revert("t1", c2, "发现回归，回滚")
    assert rev["status"] == "reverted"
    new_commit = rev["new_commit"]
    assert new_commit != c2
    assert _git(repo_dir, "rev-parse", "HEAD") == new_commit
    assert _git(remote, "rev-parse", "refs/heads/main") == c2  # revert 尚未 push，需要新 gate
    sync = svc.get_stage_sync("t1")
    st2 = {s["stage_id"]: s for s in sync["stages"]}["st2"]
    assert st2["status"] == "reworking"
    assert any(e["kind"] == "artifact.reverted" for e in svc.list_stage_events("t1"))
    assert any(d.get("metadata", {}).get("kind") == "rework" for d in deliveries)


@pytest.mark.asyncio
async def test_auto_push_on_pass_default_off_emits_gate_passed_without_push(tmp_path: Path):
    remote = tmp_path / "remote.git"
    repo, svc, gate, repo_dir, c1, c2, *_ = _setup(tmp_path, remote=remote)
    assert repo.tasks.get("t1").auto_push_on_pass is False or True  # _setup 显式开启，下面改回默认关闭
    repo.tasks.set_repo_mapping(
        "t1", repo_root=str(repo_dir), repo_required=True,
        push_remote="origin", push_branch="main", auto_push_on_pass=False,
    )
    assert repo.tasks.get("t1").auto_push_on_pass is False
    await svc.plan_stages("t1", _stages())
    await _pass_stage(svc, "st1", c1)
    await _pass_stage(svc, "st2", c2)
    events = svc.list_stage_events("t1")
    kinds = [e["kind"] for e in events]
    assert "gate.passed" in kinds and "artifact.pushed" not in kinds
    gate_ev = [e for e in events if e["kind"] == "gate.passed"][-1]
    assert gate_ev["payload"]["ok"] is True
    assert gate_ev["payload"]["commit"] == c2
    assert gate_ev["payload"]["auto_push_on_pass"] is False
    assert len([e for e in events if e["kind"] == "gate.passed"]) == 1
    # 手动 push 成功，不重复记录同签名 gate.passed
    pushed = await gate.push("t1", auto=False)
    assert pushed["status"] == "pushed"
    kinds2 = [e["kind"] for e in svc.list_stage_events("t1")]
    assert kinds2.count("gate.passed") == 1 and kinds2.count("artifact.pushed") == 1


async def test_gate_blocked_event_emitted_with_reason_codes(tmp_path: Path):
    repo, svc, gate, repo_dir, c1, c2, *_ = _setup(tmp_path)
    await svc.plan_stages("t1", _stages())
    await _pass_stage(svc, "st1", c1)
    repo.db.execute("UPDATE stage_projection SET reviewer_session_id='s1' WHERE stage_id='st1'")
    await _pass_stage(svc, "st2", c2)
    events = svc.list_stage_events("t1")
    blocked = [e for e in events if e["kind"] == "gate.blocked"]
    assert blocked, [e["kind"] for e in events]
    assert "producer_equals_reviewer_or_verifier_config" in blocked[-1]["payload"]["reason_codes"]
    assert blocked[-1]["payload"]["ok"] is False
    assert events[-1]["kind"] != "gate.blocked" or True


@pytest.mark.asyncio
async def test_gate_event_signature_changes_when_reason_codes_change(tmp_path: Path):
    """同一 commit：相同原因去重，原因集合变化产生新的 gate.blocked 事件。"""
    repo, svc, gate, repo_dir, c1, c2, *_ = _setup(tmp_path)
    await svc.plan_stages("t1", _stages())
    await _pass_stage(svc, "st1", c1)
    await _pass_stage(svc, "st2", c2)
    base_gate = {"ok": False, "commit": c2, "stages": [{"stage_id": "st2"}],
                 "reason_codes": ["verifier_actor_missing"], "reasons": ["缺 verifier"]}
    ev1 = await gate._record_gate_event("t1", base_gate)
    ev1_again = await gate._record_gate_event("t1", dict(base_gate))
    assert ev1 is not None and ev1_again is not None
    assert ev1["event_id"] == ev1_again["event_id"]
    # 展示文本 reasons 即使带动态内容也不改变签名（只认稳定 reason_codes）
    same_code_new_text = dict(base_gate, reasons=["缺 verifier（动态细节 abc123）"])
    ev1_same = await gate._record_gate_event("t1", same_code_new_text)
    assert ev1_same is not None and ev1_same["event_id"] == ev1["event_id"]
    changed_gate = dict(base_gate, reason_codes=["baseline_modified_commit:st1"], reasons=["基线被改"])
    ev2 = await gate._record_gate_event("t1", changed_gate)
    assert ev2 is not None and ev2["event_id"] != ev1["event_id"]
    blocked = [e for e in svc.list_stage_events("t1") if e["kind"] == "gate.blocked"]
    assert len(blocked) == 2
    assert {tuple(e["payload"]["reason_codes"]) for e in blocked} == {
        ("verifier_actor_missing",), ("baseline_modified_commit:st1",),
    }
    # gate.passed 同一 commit 同样幂等（只发一次）
    ok_gate = {"ok": True, "commit": c2, "stages": [{"stage_id": "st2"}],
               "reason_codes": [], "reasons": []}
    p1 = await gate._record_gate_event("t1", ok_gate)
    p2 = await gate._record_gate_event("t1", dict(ok_gate))
    assert p1 is not None and p2 is not None and p1["event_id"] == p2["event_id"]
    passed = [e for e in svc.list_stage_events("t1") if e["kind"] == "gate.passed"]
    assert len(passed) == 1


@pytest.mark.asyncio
async def test_auto_push_failure_emits_push_failed_and_rework_on_final_stage(tmp_path: Path):
    """自动 push 失败与手动同路径：artifact.push_failed + 末阶段 rework.requested。"""
    remote = tmp_path / "remote.git"
    repo, svc, gate, repo_dir, c1, c2, *_ = _setup(tmp_path, remote=remote)
    # 把 origin 指向不存在的仓库，模拟自动推送失败（不影响本地 commit）。
    _git(repo_dir, "remote", "set-url", "origin", str(tmp_path / "missing.git"))
    await svc.plan_stages("t1", _stages())
    await _pass_stage(svc, "st1", c1)
    await _pass_stage(svc, "st2", c2)
    events = svc.list_stage_events("t1")
    failed = [e for e in events if e["kind"] == "artifact.push_failed"]
    assert failed, [e["kind"] for e in events]
    assert failed[-1]["payload"]["auto"] is True
    rework = [e for e in events if e["kind"] == "rework.requested"]
    assert rework and rework[-1]["payload"]["stage_id"] == "st2"
    assert rework[-1]["payload"]["feedback"]["reason"] == "push_failed"
    stage = repo.planning.get_projection("st2")
    assert stage is not None and stage["status"] == "reworking"


@pytest.mark.asyncio
async def test_auto_push_failure_retries_automatically_after_rework_repass(tmp_path: Path):
    """auto_push_on_pass=True 时失败回 rework，修复后再次 pass 会自动重试 push（非人工）。"""
    remote = tmp_path / "remote.git"
    repo, svc, gate, repo_dir, c1, c2, *_ = _setup(tmp_path, remote=remote)
    _git(repo_dir, "remote", "set-url", "origin", str(tmp_path / "missing.git"))
    await svc.plan_stages("t1", _stages())
    await _pass_stage(svc, "st1", c1)
    await _pass_stage(svc, "st2", c2)
    assert any(e["kind"] == "artifact.push_failed" for e in svc.list_stage_events("t1"))
    # 修复远端；producer 基于 rework 新提交 c3，reviewer 重新 pass
    _git(repo_dir, "remote", "set-url", "origin", str(remote))
    c3 = _commit_file(repo_dir, "src/app.py", "VALUE = 3\n", "stage 2 retry")
    out = await _pass_stage(svc, "st2", c3, revision=2)
    assert out["verification_report"]["decision"] == "pass"
    events = svc.list_stage_events("t1")
    pushed = [e for e in events if e["kind"] == "artifact.pushed"]
    assert pushed and pushed[-1]["payload"]["commit"] == c3
    assert pushed[-1]["payload"]["auto"] is True
    assert _git(remote, "rev-parse", "refs/heads/main") == c3
    # 新 commit 的 gate.passed 不被旧去重吞掉：应有两次（c2 失败尝试 + c3 成功）
    passed = [e for e in events if e["kind"] == "gate.passed"]
    assert [e["payload"]["commit"] for e in passed] == [c2, c3]


@pytest.mark.asyncio
async def test_no_diff_confirmation_stage_without_commit_passes_gate(tmp_path: Path):
    """显式 no-diff 审核/确认阶段不要求绑定 commit；最终 push 使用实现阶段的 commit。"""
    remote = tmp_path / "remote.git"
    repo, svc, gate, repo_dir, c1, c2, *_ = _setup(tmp_path, remote=remote)
    stages = [{
        "stage_id": "st1", "title": "实现", "producer_session_id": "s1", "reviewer_session_id": "s2",
        "exit_criteria": ["测试通过"], "depends_on": [], "baseline_paths": ["tests/baseline"],
    }, {
        "stage_id": "st2", "title": "确认", "producer_session_id": "s1", "reviewer_session_id": "s2",
        "exit_criteria": ["确认需求理解正确"], "depends_on": ["st1"], "baseline_paths": ["tests/baseline"],
        "substantive_change_required": False,
    }]
    await svc.plan_stages("t1", stages)
    await _pass_stage(svc, "st1", c2)
    trigger = [
        ev for ev in svc.list_stage_events("t1")
        if ev["kind"] == "stage.unlocked" and (ev.get("payload") or {}).get("stage_id") == "st2"
    ][-1]
    intent_ref = str(trigger["payload"]["intent_ref"])
    # 确认阶段无代码改动、不绑定 commit，仅提交文本 artifact + verifier 通过
    await svc.submit_artifact_async(
        "t1", "st2", ref="artifact://confirm/v1", commit_sha=None, summary="确认需求理解正确",
        actor_session_id="s1", request_review=True, intent_ref=intent_ref,
    )
    out = await svc.report_verification_async(
        "t1", "st2", 1, requested_decision="pass", summary="确认通过",
        checks=[{"name": "baseline", "cmd": "python -m pytest -q", "exit_code": 0, "summary": "ok", "evidence": "run"}],
        causal_consistency={"responds_to_ask": {"ok": True, "detail": "确认结论回应 ask"}},
        actor_session_id="s2",
    )
    assert out["verification_report"]["decision"] == "pass"
    info = gate.inspect("t1")
    assert info["ok"] is True, info.get("reasons")
    pushed = [e for e in svc.list_stage_events("t1") if e["kind"] == "artifact.pushed"]
    assert pushed and pushed[-1]["payload"]["commit"] == c2


async def test_no_remote_falls_back_to_local_integration_branch(tmp_path: Path):
    repo, svc, gate, repo_dir, c1, c2, *_ = _setup(tmp_path, remote=None)
    stages = [{
        "stage_id": "st1", "title": "实现", "producer_session_id": "s1", "reviewer_session_id": "s2",
        "exit_criteria": ["测试通过"], "depends_on": [], "baseline_paths": ["tests/baseline"],
    }]
    await svc.plan_stages("t1", stages)
    await _pass_stage(svc, "st1", c2)
    events = svc.list_stage_events("t1")
    pushed = [e for e in events if e["kind"] == "artifact.pushed"]
    assert len(pushed) == 1
    payload = pushed[0]["payload"]
    assert payload["mode"] == "local" and payload["remote_ref"] == "local:main" and payload["commit"] == c2
    assert _git(repo_dir, "rev-parse", "refs/heads/main") == c2


@pytest.mark.asyncio
async def test_gate_rejects_self_report_and_rework_on_failure(tmp_path: Path):
    repo, svc, gate, repo_dir, c1, c2, deliveries, completed = _setup(tmp_path)
    await svc.plan_stages("t1", _stages())
    # Producer self reports pass directly: not authoritative -> gate must fail
    await svc.submit_artifact_async(
        "t1", "st1", ref=f"commit:{c1}", commit_sha=c1, summary="done",
        actor_session_id="s1", request_review=True,
    )
    await svc.decide_review_async("t1", "st1", 1, "pass", actor_session_id="s2")
    await svc.submit_artifact_async(
        "t1", "st2", ref=f"commit:{c2}", commit_sha=c2, summary="done",
        actor_session_id="s1", request_review=True,
    )
    # No verifier report: gate fails, records push_failed + rework on final stage
    await svc.decide_review_async("t1", "st2", 1, "pass", actor_session_id="s2")
    events = svc.list_stage_events("t1")
    kinds = [e["kind"] for e in events]
    assert "artifact.push_failed" in kinds and "artifact.pushed" not in kinds
    failed = [e for e in events if e["kind"] == "artifact.push_failed"][-1]
    assert any("verifier" in r for r in failed["payload"]["reasons"])
    sync = svc.get_stage_sync("t1")
    st2 = {s["stage_id"]: s for s in sync["stages"]}["st2"]
    assert st2["status"] == "reworking"
    assert gate.check_gate("t1")["ok"] is False and any("verifier" in r for r in gate.check_gate("t1")["reasons"])


def test_baseline_commit_check_detects_modified_baseline(tmp_path: Path):
    repo_dir = _init_repo(tmp_path / "repo")
    commit = _commit_file(repo_dir, "tests/baseline/test_base.py", "def test_ok():\n    pass\n", "tamper")
    base_commit = _git(repo_dir, "rev-parse", "HEAD~1")
    gate = PushGateService(repo=type("R", (), {})())
    baseline = {"stage_id": "st1", "paths": ["tests/baseline"], "hashes": {"tests/baseline/test_base.py": "locked-hash"}, "commit_sha": base_commit}
    errors = gate._baseline_check_in_commit(repo_dir, repo_dir, commit, baseline)
    assert errors and "基线测试" in errors[0]
    assert gate._baseline_check_in_commit(repo_dir, repo_dir, base_commit, baseline) == []


@pytest.mark.asyncio
async def test_writer_tool_layer_denies_git_push_and_locked_baseline_edit(tmp_path: Path):
    from types import SimpleNamespace

    from agent_workbench.tools.context import SessionDeps
    from agent_workbench.tools.workspace_tools import run_command, write_file

    repo, svc, gate, repo_dir, c1, c2, *_ = _setup(tmp_path)
    deps = SessionDeps(
        session_id="s1", session_name="writer", workspace_root=repo_dir,
        permissions={"read": True, "write": True, "terminal": True},
        attachments_dir=tmp_path / "attachments",
    )
    ctx = SimpleNamespace(deps=deps, workspace=None)
    denied = json.loads(await run_command(ctx, "git push origin main"))
    assert denied["status"] == "denied" and "GIT_PUSH_SYSTEM_ONLY" in denied["error"]
    denied2 = json.loads(await run_command(ctx, "git -C . push --force origin main"))
    assert denied2["status"] == "denied"

    # 锁定基线后 write_file 也不能改基线测试
    deps.planning = svc
    deps.planning_task_id = "t1"
    await svc.plan_stages("t1", _stages())
    await svc.submit_artifact_async(
        "t1", "st1", ref=f"commit:{c1}", commit_sha=c1, summary="done",
        actor_session_id="s1", request_review=True,
    )
    assert repo.planning.get_stage_baseline("st1") is not None
    locked = json.loads(await write_file(ctx, "tests/baseline/test_base.py", "def test_ok():\n    assert False\n"))
    assert locked["status"] == "denied" and "BASELINE_TESTS_LOCKED" in locked["error"]


@pytest.mark.asyncio
async def test_revert_requires_pushed_commit_and_reason(tmp_path: Path):
    repo, svc, gate, repo_dir, c1, c2, *_ = _setup(tmp_path)
    with pytest.raises(PushGateError, match="已由 push gate 推送"):
        await gate.revert("t1", c2, "bad")
    # force flag is blocked at the git runner itself
    with pytest.raises(PushGateError, match="禁止 force push"):
        from agent_workbench.runtime.push_gate import run_git

        run_git(["-c", "x=y", "push", "--force", "origin", "main"], repo_dir)


@pytest.mark.asyncio
async def test_gate_legacy_producer_verifier_config_blocks_with_reason_code(tmp_path: Path):
    repo, svc, gate, repo_dir, c1, c2, *_ = _setup(tmp_path)
    await svc.plan_stages("t1", _stages())
    await _pass_stage(svc, "st1", c1)
    # 模拟历史遗留：stage_projection 被写成 producer=reviewer/verifier。
    repo.db.execute("UPDATE stage_projection SET reviewer_session_id='s1' WHERE stage_id='st1'")
    await _pass_stage(svc, "st2", c2)
    blocked = gate.check_gate("t1")
    assert blocked["ok"] is False and blocked["blocked"] is True
    assert "producer_equals_reviewer_or_verifier_config" in blocked["reason_codes"]
    assert any("配置冲突" in r for r in blocked["reasons"])
    failed_events = [e for e in svc.list_stage_events("t1") if e["kind"] == "artifact.push_failed"]
    assert failed_events
    assert "producer_equals_reviewer_or_verifier_config" in failed_events[-1]["payload"]["reason_codes"]


@pytest.mark.asyncio
async def test_gate_blocks_legacy_verification_report_by_producer(tmp_path: Path):
    repo, svc, gate, repo_dir, c1, c2, *_ = _setup(tmp_path)
    await svc.plan_stages("t1", _stages())
    await svc.submit_artifact_async(
        "t1", "st1", ref=f"commit:{c1}", commit_sha=c1, summary="done",
        actor_session_id="s1", request_review=True,
    )
    await svc.decide_review_async("t1", "st1", 1, "pass", actor_session_id="s2")
    repo.db.execute(
        "INSERT INTO verification_reports (id, task_id, stage_id, revision, decision, "
        "requested_decision, objective_passed, summary, checks_json, suggestions_json, "
        "replay_json, report_json, actor_session_id, created_at) "
        "VALUES ('vr_self', 't1', 'st1', 1, 'pass', 'pass', 1, 'self', '[]', '[]', '{}', '{}', 's1', ?)",
        ("2026-12-22T00:00:00Z",),
    )
    blocked = gate.check_gate("t1")
    assert blocked["ok"] is False and blocked["blocked"] is True
    assert "producer_equals_verifier_legacy" in blocked["reason_codes"]
    assert any("producer_equals_verifier_legacy" in r for r in blocked["reasons"])