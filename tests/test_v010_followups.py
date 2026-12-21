"""v0.1.0 后续验收：迁移 29/30、R-02 分位/持久化、D-1 聚合验收、D-3 冲突、P1 元工具。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_workbench.api.schemas import GroupCreatePayload, GroupUpdatePayload
from agent_workbench.domain.entities import ModelConfig, Session
from agent_workbench.runtime.conversation import ConversationManager
from agent_workbench.runtime.events import EventBus
from agent_workbench.runtime.manager import RuntimeManager
from agent_workbench.runtime.memory import MemoryService
from agent_workbench.runtime.observability import ObservabilityMixin
from agent_workbench.runtime.metrics import RuntimeMetrics
from agent_workbench.security.credentials import CredentialStore
from agent_workbench.storage.database import Database
from agent_workbench.storage.migrations import MIGRATIONS, apply_migrations, current_version
from agent_workbench.storage.repositories import Repository
from agent_workbench.tools.context import SessionDeps
from agent_workbench.tools.meta_tools import (
    ask_user,
    budget_self_check,
    detect_verification_command,
    run_verification,
)
from agent_workbench.tools.registry import build_default_registry
from agent_workbench.application.services.session import SessionService


def _repo(tmp_path: Path) -> Repository:
    db = Database(tmp_path / "followups.db")
    apply_migrations(db)
    return Repository(db)


def _sessions(repo: Repository, ids=("s_user", "s_a", "s_b")):
    model = repo.models.create(ModelConfig(
        id="m1", display_name="T", provider="deepseek",
        base_url="https://api.deepseek.com", model_id="deepseek-chat",
    ))
    for session_id in ids:
        repo.sessions.create(Session(
            id=session_id, name=session_id, model_config_id=model.id,
            model_snapshot=model.snapshot(),
        ))


def _manager(tmp_path: Path, repo: Repository) -> RuntimeManager:
    bus = EventBus()
    bus.set_journal(repo.events)
    return RuntimeManager(
        repo=repo,
        credentials=CredentialStore(repo.secrets),
        event_bus=bus,
        conversations=ConversationManager(tmp_path / "conversations.db"),
        memory=MemoryService(tmp_path / "memory.db", project_id="test"),
    )


async def _make_group(manager: RuntimeManager, tmp_path: Path, **kwargs):
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    return await manager.create_group(
        name="验收群", objective="交付可验证结果",
        member_session_ids=["s_user", "s_a", "s_b"],
        roles={"s_user": "user"}, workspace_path=str(ws), handoff="task", **kwargs,
    )


# ---- Migration 29 语义（在 28 基线上升级） ---------------------------------

def test_migration_29_upgrades_legacy_rows_and_isolates_scope(tmp_path):
    db = Database(tmp_path / "m29.db")
    # 只应用 <=28 的迁移，构造一条旧群组信号（没有 scope 列）
    for version, script in sorted(MIGRATIONS, key=lambda item: item[0]):
        if version > 28:
            break
        with db.transaction() as conn:
            conn.executescript(script)
            conn.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (?, datetime('now'))",
                (version,),
            )
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO group_intent_signals(
                id, group_id, session_id, turn_id, kind, reason,
                details_json, status, created_at
            ) VALUES ('gis_old','grp_old','s1','t1','blocked','旧信号','{}','open','2026-01-01T00:00:00Z')
            """
        )
    assert current_version(db) == 28
    result = apply_migrations(db)
    assert result.from_version == 28
    assert 29 in result.applied and 30 in result.applied
    assert current_version(db) == max(v for v, _ in MIGRATIONS)

    repo = Repository(db)
    old_rows = repo.groups.list_intent_signals("grp_old", scope="group")
    assert len(old_rows) == 1
    assert old_rows[0]["reason"] == "旧信号" and old_rows[0]["scope"] == "group"
    # 新索引存在、旧索引被删
    indexes = {
        row["name"] for row in db.query(
            "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='group_intent_signals'"
        )
    }
    assert "idx_gis_target" in indexes
    assert "idx_gis_group" not in indexes
    # scope 隔离：collab 查询看不到旧 group 行
    assert repo.groups.list_intent_signals("grp_old", scope="collab") == []
    # 写一条 collab 信号，不污染 group 查询
    repo.groups.add_intent_signal(
        group_id="grp_old", session_id="s2", turn_id="t2", kind="need_info",
        reason="协作缺信息", scope="collab",
    )
    assert len(repo.groups.list_intent_signals("grp_old", scope="group")) == 1
    assert len(repo.groups.list_intent_signals("grp_old", scope="collab")) == 1
    assert repo.groups.open_intent_signal("grp_old", scope="collab")["reason"] == "协作缺信息"


def test_migration_30_from_29_preserves_rows_and_uses_new_tables(tmp_path):
    db = Database(tmp_path / "m30.db")
    for version, script in sorted(MIGRATIONS, key=lambda item: item[0]):
        if version > 29:
            break
        with db.transaction() as conn:
            conn.executescript(script)
            conn.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (?, datetime('now'))",
                (version,),
            )
    assert current_version(db) == 29
    with db.transaction() as c:
        c.execute(
            """INSERT INTO group_intent_signals(
                id, group_id, session_id, turn_id, kind, reason, details_json,
                status, created_at, scope
            ) VALUES ('gis_old','grp_old','s1','t1','blocked','旧信号','{}',
                      'open','2026-01-01T00:00:00Z','group')"""
        )
    result = apply_migrations(db)
    assert result.from_version == 29 and result.applied[:1] == [30]
    assert current_version(db) == max(v for v, _ in MIGRATIONS)
    assert 30 in result.applied
    repo = Repository(db)
    rows = repo.groups.list_intent_signals("grp_old", scope="group")
    assert len(rows) == 1 and rows[0]["reason"] == "旧信号"
    assert db.scalar("SELECT COUNT(*) FROM group_done_criteria_reports") == 0
    assert db.scalar("SELECT COUNT(*) FROM group_file_writes") == 0

    report = repo.groups.add_done_criteria_report(
        group_id="grp_old", session_id="s1", turn_id="t2",
        satisfied=True, evidence="ok", round_no=1,
    )
    assert report["id"].startswith("gdcr_")
    write = repo.groups.add_group_file_write(
        group_id="grp_old", session_id="s1", turn_id="t2",
        tool="write_file", path="src/a.py", round_no=1,
    )
    assert write["id"].startswith("gfw_")
    plan = db.query(
        """EXPLAIN QUERY PLAN
           SELECT * FROM group_intent_signals
           WHERE scope=? AND group_id=? ORDER BY created_at DESC LIMIT 50""",
        ("group", "grp_old"),
    )
    assert any("idx_gis_target" in str(value) for row in plan for value in dict(row).values())


# ---- R-02 分位与持久化 ------------------------------------------------------

def test_metrics_quantiles_linear_interpolation():
    metrics = RuntimeMetrics()
    assert metrics.timing_summary("empty") == {
        "count": 0, "avg": 0.0, "max": 0.0, "p50": 0.0, "p95": 0.0, "p99": 0.0,
    }
    for value in (10, 20, 30, 40, 50):
        metrics.observe_ms("x", value)
    summary = metrics.timing_summary("x")
    assert summary["count"] == 5 and summary["avg"] == 30.0 and summary["max"] == 50.0
    assert summary["p50"] == 30.0
    assert summary["p95"] == 48.0   # rank = 0.95*4 = 3.8 -> 40 + 10*0.8
    assert summary["p99"] == 49.6   # rank = 3.96 -> 40 + 10*0.96


def test_metrics_snapshot_persists_and_survives_restart(tmp_path):
    repo = _repo(tmp_path)
    manager = _manager(tmp_path, repo)
    manager.metrics.observe_ms("inference.wait_ms", 12.0)
    manager.metrics.inc("watchdog.scans_total", 3)
    persisted = manager._persist_metrics_snapshot()
    assert persisted is not None
    first = manager.metrics_snapshot()
    assert first["last_persisted"]["watchdog"]["scans_total"] == 3
    assert "last_persisted" not in first["last_persisted"]
    assert first["turns"]["duration_ms"]["p50"] == 0.0
    assert first["metrics_history"]["count"] == 1
    assert first["metrics_history"]["recent"][-1]["watchdog_scans_total"] == 3

    restarted = _manager(tmp_path, repo)
    snapshot = restarted.metrics_snapshot()
    assert snapshot["last_persisted"]["generated_at"] == persisted["generated_at"]
    assert snapshot["last_persisted"]["watchdog"]["scans_total"] == 3
    assert snapshot["metrics_history"]["count"] == 1
    capped = snapshot["metrics_history"]["recent"][-1]["tool_output_capped_total"]
    assert isinstance(capped, int) and capped >= 0  # 进程级工具指标可能被其他用例累加
    # 趋势历史跨重启保留，可继续追加
    restarted._persist_metrics_snapshot()
    assert restarted.metrics_snapshot()["metrics_history"]["count"] == 2
    # watchdog 搬移复核：manager 直接继承 ObservabilityMixin，无重复定义
    assert issubclass(RuntimeManager, ObservabilityMixin)
    for name in ("scan_pending", "_watchdog_loop", "metrics_snapshot"):
        assert name not in RuntimeManager.__dict__
        assert hasattr(RuntimeManager, name)


# ---- D-1 done_criteria 自报 + 聚合验收 + D-2 暂停合流 ---------------------

@pytest.mark.asyncio
async def test_done_criteria_mixed_legacy_and_structured_members(tmp_path):
    """结构化成因 + legacy 字符串成员混用时：全员仍按群组规则自报，
    未自报会被驳回且 verdict 事件带原因；补报后可正常通过。"""
    repo = _repo(tmp_path)
    _sessions(repo)
    manager = _manager(tmp_path, repo)
    group = await _make_group(manager, tmp_path)
    manager.set_member_intents(group.id, {
        "s_a": {
            "role": "backend", "goal": "接口实现", "scope": "api",
            "done_criteria": "pytest 通过", "handoff_rule": "交给前端",
        },
        "s_b": "旧版成员：负责验收",
    })
    captured: list[dict] = []
    manager.event_bus.subscribe(
        lambda e: captured.append(dict(e.data)) if e.kind == "group" else None
    )
    manager.record_done_criteria_report(
        group.id, "s_a", "t_a", satisfied=True, evidence="pytest 退出码 0",
    )
    rejected = manager.record_group_verdict(group.id, "s_b", True, "前端 OK")
    assert rejected["verdict"] == "rejected"
    assert rejected["aggregate"]["missing"] == ["s_b"]
    verdict_events = [e for e in captured if e.get("status") == "verdict"]
    assert verdict_events and "未自报成员：s_b" in verdict_events[-1]["reason"]

    group2 = repo.groups.get(group.id)
    group2.status = "active"
    group2.verdict = None
    repo.groups.update(group2)
    manager.record_done_criteria_report(
        group.id, "s_b", "t_b", satisfied=True, evidence="验收通过",
    )
    accepted = manager.record_group_verdict(group.id, "s_b", True, "done")
    assert accepted["verdict"] == "accepted"
    assert accepted["aggregate"]["passed"] is True
    await manager.shutdown()

@pytest.mark.asyncio
async def test_done_criteria_aggregate_accepts_only_when_all_reported(tmp_path):
    repo = _repo(tmp_path)
    _sessions(repo)
    manager = _manager(tmp_path, repo)
    group = await _make_group(manager, tmp_path)

    # 没有自报：保持 verdict_only 兼容
    legacy = manager.record_group_verdict(group.id, "s_b", True, "legacy")
    assert legacy["verdict"] == "accepted"
    assert legacy["aggregate"]["mode"] == "verdict_only"

    # 重置群组为 active 供聚合场景使用
    group = repo.groups.get(group.id)
    group.status = "active"
    group.verdict = None
    repo.groups.update(group)

    # s_a 自报达成，但 s_b 未自报：末位 accepted 被强制驳回并写明缺口
    report = manager.record_done_criteria_report(
        group.id, "s_a", "t_a", satisfied=True, evidence="pytest 退出码 0",
    )
    assert report["status"] == "ok" and report["report"]["satisfied"] is True
    aggregate = manager.record_group_verdict(group.id, "s_b", True, "我看没问题")
    assert aggregate["verdict"] == "rejected"
    assert aggregate["aggregate"]["mode"] == "criteria_aggregate"
    assert aggregate["aggregate"]["missing"] == ["s_b"]
    assert "未自报成员：s_b" in aggregate["reason"]
    assert aggregate["will_end"] is False

    # s_b 也自报达成 → 通过
    manager.record_done_criteria_report(
        group.id, "s_b", "t_b", satisfied=True, evidence="验收通过",
    )
    accepted = manager.record_group_verdict(group.id, "s_b", True, "done")
    assert accepted["verdict"] == "accepted"
    assert accepted["aggregate"]["passed"] is True
    assert accepted["will_end"] is True
    await manager.shutdown()


@pytest.mark.asyncio
async def test_done_criteria_not_satisfied_pauses_and_unblocks_on_resume(tmp_path):
    repo = _repo(tmp_path)
    _sessions(repo)
    manager = _manager(tmp_path, repo)
    group = await _make_group(manager, tmp_path)

    result = manager.record_done_criteria_report(
        group.id, "s_a", "t_a", satisfied=False, evidence="接口契约缺失",
    )
    assert result["status"] == "ok" and result["paused"] is True
    fresh = repo.groups.get(group.id)
    assert fresh.status == "paused" and fresh.auto_relay is False
    signal = repo.groups.open_intent_signal(group.id, scope="group")
    assert signal is not None and signal["kind"] == "blocked"
    assert "完成判据未达成" in signal["reason"]
    assert signal["details"]["source"] == "done_criteria_report"

    async def _noop_continue(_group) -> None:
        return None

    manager._continue_group_after_resume = _noop_continue
    await manager.resume_group(group.id)
    fresh = repo.groups.get(group.id)
    assert fresh.status == "active"
    assert repo.groups.open_intent_signal(group.id, scope="group") is None
    await manager.shutdown()


# ---- D-3 共享工作区写入冲突 -------------------------------------------------

@pytest.mark.asyncio
async def test_group_file_write_conflict_detected_across_members(tmp_path):
    repo = _repo(tmp_path)
    _sessions(repo)
    manager = _manager(tmp_path, repo)
    group = await _make_group(manager, tmp_path)
    captured: list[dict] = []
    manager.event_bus.subscribe(
        lambda e: captured.append(dict(e.data)) if e.kind == "group" else None
    )

    first = manager.record_group_file_write(
        group.id, "s_a", "t_a", tool="write_file", path="src/app.py",
    )
    assert first["conflict"] is False
    same = manager.record_group_file_write(
        group.id, "s_a", "t_a2", tool="write_file", path="src/app.py",
    )
    assert same["conflict"] is False  # 同一成员重复写不告警
    conflict = manager.record_group_file_write(
        group.id, "s_b", "t_b", tool="apply_patch", path="src/app.py",
    )
    assert conflict["conflict"] is True
    assert conflict["conflicting_sessions"] == ["s_a"]
    events = [e for e in captured if e.get("status") == "shared_state_conflict"]
    assert len(events) == 1
    assert events[0]["group_id"] == group.id and events[0]["path"] == "src/app.py"
    # 不同路径不冲突
    other = manager.record_group_file_write(
        group.id, "s_b", "t_b2", tool="write_file", path="src/other.py",
    )
    assert other["conflict"] is False
    await manager.shutdown()


# ---- F-13 retry_limit 可配置 -----------------------------------------------

@pytest.mark.asyncio
async def test_retry_limit_create_update_and_schema_validation(tmp_path):
    repo = _repo(tmp_path)
    _sessions(repo)
    manager = _manager(tmp_path, repo)
    group = await _make_group(manager, tmp_path, retry_limit=2)
    assert repo.groups.get(group.id).retry_limit == 2
    try:
        # 运行中只允许改目标文案；先让协作空闲，再验证 retry_limit 可更新。
        repo.collaborations.update_status(group.collaboration_id, "completed")
        updated = manager.update_group(group.id, retry_limit=0)
        assert updated.retry_limit == 0
        assert repo.groups.get(group.id).retry_limit == 0
        payload = GroupCreatePayload(name="g", member_session_ids=["a", "b"])
        assert payload.retry_limit == 5
        assert GroupUpdatePayload(retry_limit=7).retry_limit == 7
        with pytest.raises(Exception):
            GroupCreatePayload(name="g", member_session_ids=["a", "b"], retry_limit=-1)
    finally:
        await manager.shutdown()


# ---- P1 元工具 --------------------------------------------------------------

class _FakeWorkspace:
    def __init__(self, exit_code: int = 0, stdout: str = "ok", stderr: str = ""):
        self.exit_code = exit_code
        self.stdout = stdout
        self.stderr = stderr
        self.commands: list[str] = []

    async def run(self, command: str, *, shell: bool = True, cwd: str | None = None, timeout=None):
        self.commands.append(command)
        return SimpleNamespace(exit_code=self.exit_code, stdout=self.stdout, stderr=self.stderr)


def _deps(tmp_path: Path, **kwargs) -> SessionDeps:
    return SessionDeps(
        session_id="s1", session_name="S1", workspace_root=tmp_path,
        permissions={"read": True, "write": True, "terminal": True},
        attachments_dir=tmp_path / "attachments", **kwargs,
    )


@pytest.mark.asyncio
async def test_ask_user_routes_to_group_signal_or_session_callback(tmp_path):
    calls: list[tuple] = []

    async def fake_signal(kind: str, reason: str, details=None):
        calls.append((kind, reason, details))
        return {"status": "ok", "paused": True}

    deps = _deps(tmp_path, group_intent_signal=fake_signal, group_id="grp1")
    result = await ask_user(SimpleNamespace(deps=deps), "请确认是否删除旧接口？", "影响 v1 客户端")
    assert '"status":"waiting_user"' in result
    assert calls[0][0] == "need_info" and calls[0][1] == "请确认是否删除旧接口？"
    assert calls[0][2]["source"] == "ask_user"

    session_calls: list[tuple] = []

    async def fake_user_question(question: str, details: str = ""):
        session_calls.append((question, details))
        return {"status": "ok", "signal_id": "gis_1"}

    deps2 = _deps(tmp_path, user_question=fake_user_question)
    result2 = await ask_user(SimpleNamespace(deps=deps2), "选 A 还是 B？")
    assert '"scope":"session"' in result2 and session_calls == [("选 A 还是 B？", "")]


@pytest.mark.asyncio
async def test_budget_self_check_reads_snapshot(tmp_path):
    async def snapshot():
        return {"available": True, "task_id": "task1", "blocked": False, "remaining": {"max_tokens": 10}}

    out = await budget_self_check(SimpleNamespace(deps=_deps(tmp_path, budget_snapshot=snapshot)))
    assert '"available":true' in out and '"task_id":"task1"' in out
    out2 = await budget_self_check(SimpleNamespace(deps=_deps(tmp_path)))
    assert '"available":false' in out2


@pytest.mark.asyncio
async def test_run_verification_autodetect_and_explicit(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    cmd, reason = detect_verification_command(tmp_path, "test")
    assert cmd == "python -m pytest -q" and reason

    fake_ws = _FakeWorkspace(exit_code=0, stdout="3 passed")
    deps = _deps(tmp_path)
    out = await run_verification(
        SimpleNamespace(deps=deps, workspace=fake_ws), kind="test", timeout=30,
    )
    assert '"tool":"run_verification"' in out
    assert '"passed":true' in out and '"kind":"test"' in out
    assert fake_ws.commands == ["python -m pytest -q"]

    fake_fail = _FakeWorkspace(exit_code=1, stdout="", stderr="1 failed")
    out_fail = await run_verification(
        SimpleNamespace(deps=_deps(tmp_path), workspace=fake_fail),
        kind="lint", command="python -m ruff check .",
    )
    assert '"passed":false' in out_fail and '"exit_code":1' in out_fail

    out_missing = await run_verification(
        SimpleNamespace(deps=_deps(tmp_path), workspace=_FakeWorkspace()),
        kind="typecheck",
    )
    assert '"status":"error"' in out_missing


@pytest.mark.asyncio
async def test_run_verification_requires_terminal_permission_and_registration(tmp_path):
    registry = build_default_registry()
    read_only = SimpleNamespace(permissions={"read": True, "terminal": False}, tool_policy={})
    names = {spec.name for spec in registry.for_session(
        session=read_only, workspace=tmp_path, collaboration_mode=None,
    )}
    assert "run_verification" not in names
    assert "ask_user" in names
    assert registry.get("run_verification").permission == "terminal"

    with_terminal = SimpleNamespace(permissions={"read": True, "terminal": True}, tool_policy={})
    names2 = {spec.name for spec in registry.for_session(
        session=with_terminal, workspace=tmp_path, collaboration_mode=None,
    )}
    assert "run_verification" in names2

    denied = await run_verification(
        SimpleNamespace(deps=SimpleNamespace(
            workspace_root=tmp_path,
            permissions={"read": True, "terminal": False},
        )),
        kind="test",
    )
    assert '"status":"denied"' in denied and "终端权限" in denied


@pytest.mark.asyncio
async def test_session_question_signal_is_exposed_and_resolved_by_reply(tmp_path):
    repo = _repo(tmp_path)
    _sessions(repo, ids=("s_a",))
    bus = EventBus()
    bus.set_journal(repo.events)
    submitted: list[tuple] = []

    class _FakeRuntime:
        def submit_user_message(self, session_id, text, canvas_refs=None):
            submitted.append((session_id, text, canvas_refs))

    service = SessionService(repo=repo, runtime=_FakeRuntime(), event_bus=bus)
    signal = repo.groups.add_intent_signal(
        group_id="s_a", session_id="s_a", turn_id="t1", kind="need_info",
        reason="选 A 还是 B？",
        details={"source": "ask_user", "question": "选 A 还是 B？", "details": "影响发布"},
        scope="session",
    )
    assert service.open_question("s_a")["id"] == signal["id"]
    events: list[dict] = []
    bus.subscribe(lambda e: events.append(dict(e.data)) if e.kind == "session_status" else None)

    service.send_message("s_a", "选 A")
    assert submitted == [("s_a", "选 A", None)]
    assert service.open_question("s_a") is None
    assert events and events[-1]["status"] == "queued"
    assert events[-1]["resolved_question"] is True


# ---- R-04 / legacy 意图清理扫描 --------------------------------------------

def test_scan_legacy_intents_script_detects_and_passes(tmp_path):
    import json
    import sqlite3
    import subprocess
    import sys

    db_path = tmp_path / "scan.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE agent_groups (id TEXT, name TEXT, member_intents_json TEXT)"
    )
    conn.execute(
        "INSERT INTO agent_groups VALUES ('g1', '旧群', ?)",
        (json.dumps({"s_a": "负责后端", "s_b": {"goal": "前端", "done_criteria": "通过"}}, ensure_ascii=False),),
    )
    conn.commit()
    conn.close()
    script = Path(__file__).resolve().parents[1] / "scripts" / "scan_legacy_intents.py"
    proc = subprocess.run(
        [sys.executable, str(script), "--db", str(db_path), "--json", "--fail-on-legacy"],
        capture_output=True, text=True, encoding="utf-8",
    )
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert payload["legacy_members"] == 1 and payload["items"][0]["session_id"] == "s_a"


def test_model_config_validation_contract_r04():
    from agent_workbench.application.services.model import ModelService

    svc = object.__new__(ModelService)
    ok = ModelConfig(
        id="m1", display_name="ok", provider="deepseek",
        base_url=" https://api.deepseek.com ", model_id=" deepseek-chat ",
    )
    svc.validate_model_config(ok)
    assert ok.base_url == "https://api.deepseek.com" and ok.model_id == "deepseek-chat"
    for bad in (
        ModelConfig(id="m2", display_name="x", provider="deepseek", base_url="", model_id="deepseek-chat"),
        ModelConfig(id="m3", display_name="x", provider="deepseek", base_url="ftp://x", model_id="deepseek-chat"),
        ModelConfig(id="m4", display_name="x", provider="deepseek", base_url="https://api.deepseek.com", model_id=" "),
    ):
        with pytest.raises(ValueError):
            svc.validate_model_config(bad)
    route = ModelConfig(
        id="codex", display_name="codex", provider="codex", base_url="",
        model_id="codex", capabilities={"route": "native"},
    )
    svc.validate_model_config(route)  # 路由占位模型豁免


def test_model_config_strict_env_rollback_r04(monkeypatch):
    from agent_workbench.application.services.model import ModelService

    svc = object.__new__(ModelService)
    partial = ModelConfig(
        id="m5", display_name="x", provider="deepseek", base_url="", model_id="deepseek-chat",
    )
    with pytest.raises(ValueError):
        svc.validate_model_config(partial)
    monkeypatch.setenv("AGENT_WORKBENCH_MODEL_CONFIG_STRICT", "0")
    svc.validate_model_config(partial)
    assert partial.model_id == "deepseek-chat" and partial.base_url == ""


def test_legacy_intent_audit_marks_failed_and_warns(monkeypatch):
    from agent_workbench.runtime.intent import audit_injection

    legacy = audit_injection(raw_intent="负责修复", group_objective="目标", handoff="task")
    assert legacy["legacy"] is True and legacy["structured"] is False
    assert legacy["passed"] is False and legacy["missing"] == ["done_criteria"]
    structured = audit_injection(raw_intent={"goal": "g", "done_criteria": "d"})
    assert structured["legacy"] is False and structured["passed"] is True