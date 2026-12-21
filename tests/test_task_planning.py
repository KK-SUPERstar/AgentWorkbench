"""双层任务规划（基线不可变 + agent 迭代）与事件级阶段同步测试。"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from agent_workbench.domain.entities import ModelConfig, Session, Task
from agent_workbench.runtime.task_planning import (
    PlanLockedError,
    PlanningError,
    RevisionLockError,
    StageStateError,
    StreamVersionConflict,
    TaskPlanningService,
)
from agent_workbench.storage.database import Database
from agent_workbench.storage.migrations import apply_migrations
from agent_workbench.storage.repositories import Repository


def _setup(tmp_path: Path, *, constraints: dict | None = None, event_bus=None):
    db = Database(tmp_path / "plan.db")
    applied = apply_migrations(db)
    assert 31 in applied.applied
    repo = Repository(db)
    model = repo.models.create(ModelConfig(
        id="m1", display_name="T", provider="deepseek",
        base_url="https://api.deepseek.com", model_id="deepseek-chat", context_limit=8000,
    ))
    for sid in ("s1", "s2"):
        repo.sessions.create(Session(
            id=sid, name=f"session {sid}", model_config_id=model.id,
            model_snapshot=model.snapshot(),
        ))
    repo.tasks.create(Task(
        id="t1", title="发布 v0.2.0", goal="双层任务规划 + 事件级阶段同步",
        owner_session_id="s1", constraints=constraints or {},
    ), session_ids=["s1", "s2"])
    deliveries: list[dict] = []
    escalations: list[dict] = []
    completed: list[dict] = []

    async def sink(delivery):
        deliveries.append(delivery)

    async def esc_sink(esc):
        escalations.append(esc)

    async def done_sink(done):
        completed.append(done)

    svc = TaskPlanningService(
        repo, event_bus=event_bus,
        delivery_sink=sink, escalation_sink=esc_sink, task_complete_sink=done_sink,
    )
    return repo, svc, deliveries, escalations, completed


def _items():
    return [
        {"id": "pi1", "title": "实现规划层", "criteria": "单测通过"},
        {"id": "pi2", "title": "实现事件同步", "criteria": "投影可重建"},
    ]


def _stages(*, max_rework: int = 2, max_reject: int = 1):
    return [
        {
            "stage_id": "st1", "title": "实现规划层", "plan_item_id": "pi1",
            "producer_session_id": "s1", "reviewer_session_id": "s2",
            "exit_criteria": ["单测通过"], "depends_on": [],
            "max_rework": max_rework, "max_reject": max_reject,
        },
        {
            "stage_id": "st2", "title": "实现事件同步", "plan_item_id": "pi2",
            "producer_session_id": "s1", "reviewer_session_id": "s2",
            "exit_criteria": ["投影可重建"], "depends_on": ["st1"],
            "max_rework": max_rework, "max_reject": max_reject,
        },
    ]


# ---------------------------------------------------------------------------
# 规划层
# ---------------------------------------------------------------------------
def test_baseline_is_versioned_and_immutable(tmp_path: Path):
    repo, svc, *_ = _setup(tmp_path)
    with pytest.raises(PlanningError):
        svc.set_baseline("t1", [])
    with pytest.raises(PlanningError):
        svc.set_baseline("t1", [{"id": "pi1", "title": "A"}, {"id": "pi1", "title": "B"}])

    v1 = svc.set_baseline("t1", _items())
    assert v1["baseline"]["version"] == 1
    assert [i["id"] for i in v1["items"]] == ["pi1", "pi2"]

    v2 = svc.set_baseline("t1", [
        {"id": "pi1", "title": "实现规划层（修订）", "criteria": "单测与审计通过"},
        {"id": "pi2", "title": "实现事件同步", "criteria": "投影可重建"},
        {"id": "pi3", "title": "前端接线", "criteria": "双栏可见"},
    ])
    assert v2["baseline"]["version"] == 2
    assert len(v2["baseline_history"]) == 2
    assert all("items" not in h for h in v2["baseline_history"])
    assert [i["id"] for i in v2["items"]] == ["pi1", "pi2", "pi3"]
    assert v2["items"][0]["revision"] == 2
    assert v2["items"][0]["title"] == "实现规划层（修订）"
    assert [e["kind"] for e in v2["plan_events"]] == ["plan.created", "plan.created"]

    # 数据库层不可变触发器：历史基线内容不可被改写。
    with pytest.raises(sqlite3.IntegrityError):
        repo.db.execute("UPDATE plan_baselines SET items_json='[]' WHERE task_id='t1' AND version=1")
    # 允许切换 is_current / locked。
    repo.db.execute("UPDATE plan_baselines SET is_current=is_current WHERE task_id='t1' AND version=1")


def test_locking_baseline_forces_agent_proposals_to_pending_approval(tmp_path: Path):
    repo, svc, *_ = _setup(tmp_path)
    svc.set_baseline("t1", _items())
    locked = svc.lock_baseline("t1", True)
    assert locked["locked"] is True
    assert all(i["locked"] for i in locked["items"])
    with pytest.raises(PlanLockedError):
        svc.set_baseline("t1", [{"id": "pi1", "title": "覆盖"}])

    p = svc.propose_plan_item("t1", action="add", title="补验收脚本", criteria="脚本可跑", auto_accept=True)
    assert p["item"]["approval_status"] == "pending_approval"
    assert len(p["plan"]["items"]) == 2
    assert [i["id"] for i in p["plan"]["proposals"]] == [p["item"]["id"]]

    rejected = svc.decide_plan_proposal("t1", p["item"]["id"], decision="reject", reason="不需要")
    assert rejected["items"] and len(rejected["items"]) == 2
    assert repo.planning.get_plan_item("t1", p["item"]["id"])["approval_status"] == "rejected"

    revised = svc.propose_plan_item(
        "t1", action="revise", target_item_id="pi1", title="实现规划层 v2",
        criteria="含审批", reason="发现遗漏", actor_session_id="s1", auto_accept=True,
    )
    assert revised["item"]["approval_status"] == "pending_approval"
    accepted = svc.decide_plan_proposal("t1", revised["item"]["id"], decision="accept")
    active_ids = [i["id"] for i in accepted["items"]]
    assert "pi1" not in active_ids
    assert revised["item"]["id"] in active_ids
    agent_item = next(i for i in accepted["items"] if i["id"] == revised["item"]["id"])
    assert agent_item["source"] == "agent"
    assert agent_item["revision"] == 2
    assert agent_item["parent_item_id"] == "pi1"
    kinds = [e["kind"] for e in accepted["plan_events"]]
    assert "plan.baseline_locked" in kinds and "plan.proposal_decided" in kinds and "plan.status_changed" in kinds

    dropped = svc.propose_plan_item("t1", action="drop", target_item_id="pi2", reason="合并到 v2", auto_accept=True)
    assert dropped["item"]["approval_status"] == "pending_approval"
    after_drop = svc.decide_plan_proposal("t1", dropped["item"]["id"], decision="accept")
    assert all(i["id"] != "pi2" for i in after_drop["items"])
    assert all((i.get("patch") or {}).get("action") != "drop" for i in after_drop["items"])
    assert repo.planning.get_plan_item("t1", "pi2")["superseded_by"] == dropped["item"]["id"]


def test_unlocked_agent_iteration_auto_accepts_and_tracks_history(tmp_path: Path):
    repo, svc, *_ = _setup(tmp_path)
    svc.set_baseline("t1", _items())
    added = svc.propose_plan_item(
        "t1", action="add", title="新增条目", criteria="可验证", actor_session_id="s1", auto_accept=True,
    )
    assert added["item"]["approval_status"] == "approved"
    assert added["item"]["source"] == "agent"
    added_id = added["item"]["id"]
    assert added_id in [i["id"] for i in added["plan"]["items"]]
    ev = [e for e in added["plan"]["plan_events"] if e["kind"] == "plan.item_added"][-1]
    assert ev["source"] == "agent" and ev["actor"] == "s1"
    assert "plan.status_changed" in [e["kind"] for e in added["plan"]["plan_events"]]

    dropped = svc.propose_plan_item("t1", action="drop", target_item_id="pi2", actor_session_id="s1", auto_accept=True)
    assert all(i["id"] != "pi2" for i in dropped["plan"]["items"])
    assert all((i.get("patch") or {}).get("action") != "drop" for i in dropped["plan"]["items"])

    # 锁定到单个条目：只影响目标条目。
    svc.lock_baseline("t1", True, item_id="pi1")
    p = svc.propose_plan_item("t1", action="revise", target_item_id="pi1", title="改标题", auto_accept=True)
    assert p["item"]["approval_status"] == "pending_approval"


@pytest.mark.asyncio
async def test_agent_can_create_v1_baseline_but_requires_human_approval(tmp_path: Path):
    repo, svc, *_ = _setup(tmp_path)
    assert svc.get_task_plan("t1")["auto_approve_agent_plan"] is False
    with pytest.raises(PlanningError):
        svc.propose_plan_item("t1", action="add", title="无基线不能直接迭代")

    created = svc.create_agent_baseline(
        "t1",
        [
            {"title": "Agent 规划 A", "criteria": "A 验收通过"},
            {"title": "Agent 规划 B", "criteria": "B 验收通过"},
        ],
        actor_session_id="s1", reason="用户要求自主规划",
    )
    baseline = created["baseline"]
    assert baseline["version"] == 1
    assert baseline["source"] == "agent" and baseline["created_by"] == "s1"
    assert baseline["approval_status"] == "pending_approval" and baseline["approved_by"] == ""
    assert baseline["locked"] is False
    assert created["pending_approval"] is True and created["auto_approved"] is False
    # 待审批 agent 基线条目未生效；在基线审批区整体批准，不混入单条提案列表。
    assert created["items"] == [] and created["proposals"] == []
    assert len(created["baseline"]["items"]) == 2
    kinds = [e["kind"] for e in created["plan_events"]]
    assert "plan.created_by_agent" in kinds and "plan.created" not in kinds
    ev = [e for e in created["plan_events"] if e["kind"] == "plan.created_by_agent"][-1]
    assert ev["source"] == "agent" and ev["actor"] == "s1"
    assert ev["payload"]["approval_status"] == "pending_approval"

    # 待审批时不能生成阶段、不能继续迭代、不能锁定。
    with pytest.raises(PlanningError):
        await svc.plan_stages_from_baseline("t1", producer_session_id="s1", reviewer_session_id="s2")
    with pytest.raises(PlanningError):
        svc.propose_plan_item("t1", action="add", title="待审批期间追加")
    with pytest.raises(PlanningError):
        svc.lock_baseline("t1", True)

    approved = svc.decide_agent_baseline("t1", decision="accept", actor="user", reason="人工确认")
    assert approved["baseline"]["approval_status"] == "approved"
    assert approved["baseline"]["approved_by"] == "user"
    assert approved["baseline"]["locked"] is True
    assert len(approved["items"]) == 2
    assert all(i["approval_status"] == "approved" and i["locked"] for i in approved["items"])
    kinds = [e["kind"] for e in approved["plan_events"]]
    assert "plan.baseline_approved" in kinds
    approval_ev = next(e for e in approved["plan_events"] if e["kind"] == "plan.baseline_approved")
    assert approval_ev["source"] == "human" and approval_ev["actor"] == "user"

    planned = await svc.plan_stages_from_baseline("t1", producer_session_id="s1", reviewer_session_id="s2")
    stages = planned["stage_sync"]["stages"] if "stage_sync" in planned else svc.get_stage_sync("t1")["stages"]
    item_ids = {i["id"] for i in approved["items"]}
    assert len(stages) == 2 and {s["plan_item_id"] for s in stages} == item_ids
    assert stages[0]["exit_criteria"] == ["A 验收通过"]

    # 已锁定的 agent 基线：后续迭代即使 auto_accept=True 也只能成为待审批提案。
    prop = svc.propose_plan_item(
        "t1", action="add", title="后续追加", criteria="追加验收",
        actor_session_id="s1", auto_accept=True,
    )
    assert prop["item"]["approval_status"] == "pending_approval"
    assert len(svc.get_task_plan("t1")["items"]) == 2


def test_agent_baseline_auto_approve_opt_in_and_reject_history(tmp_path: Path):
    repo, svc, *_ = _setup(tmp_path)
    settings = svc.set_plan_settings("t1", auto_approve_agent_plan=True)
    assert settings["auto_approve_agent_plan"] is True
    created = svc.create_agent_baseline(
        "t1", [{"title": "自动规划", "criteria": "自动验收"}],
        actor_session_id="s1", reason="无人值守",
    )
    assert created["auto_approved"] is True and created["pending_approval"] is False
    assert created["baseline"]["approval_status"] == "approved"
    assert created["baseline"]["approved_by"] == "auto"
    assert created["baseline"]["locked"] is True
    assert len(created["items"]) == 1 and created["items"][0]["approval_status"] == "approved"
    evs = created["plan_events"]
    kinds = [e["kind"] for e in evs]
    assert "plan.created_by_agent" in kinds and "plan.baseline_approved" in kinds
    auto_ev = next(e for e in evs if e["kind"] == "plan.baseline_approved")
    assert auto_ev["source"] == "system" and auto_ev["payload"]["approved_by"] == "auto"
    assert auto_ev["payload"]["auto"] is True
    with pytest.raises(PlanningError):
        svc.create_agent_baseline("t1", [{"title": "重复基线"}], actor_session_id="s1")

    # 另一任务：默认关闭 → 待审批 → 人工驳回 → 可重新提交新版本且旧版本保留。
    repo.tasks.create(Task(id="t2", title="驳回任务", goal="reject", owner_session_id="s1"), session_ids=["s1", "s2"])
    first = svc.create_agent_baseline("t2", [{"title": "第一版"}], actor_session_id="s1")
    rejected = svc.decide_agent_baseline("t2", decision="reject", actor="user", reason="不符合目标")
    assert rejected["baseline"]["approval_status"] == "rejected"
    assert rejected["items"] == [] and rejected["proposals"] == []
    assert rejected["plan_events"][-1]["kind"] == "plan.baseline_rejected"
    assert rejected["plan_events"][-1]["source"] == "human"
    assert {h["version"]: h["approval_status"] for h in rejected["baseline_history"]} == {1: "rejected"}
    with pytest.raises(PlanningError):
        svc.propose_plan_item("t2", action="add", title="被驳回后不能直接迭代")
    second = svc.create_agent_baseline("t2", [{"title": "第二版", "criteria": "修正验收"}], actor_session_id="s1")
    assert second["baseline"]["version"] == 2
    assert {h["version"]: h["approval_status"] for h in second["baseline_history"]} == {
        2: "pending_approval", 1: "rejected",
    }
    assert first["baseline"]["id"] != second["baseline"]["id"]


def test_human_baseline_overrides_pending_agent_baseline_preserving_history(tmp_path: Path):
    repo, svc, *_ = _setup(tmp_path)
    svc.create_agent_baseline("t1", [{"title": "Agent v1", "criteria": "agent 标准"}], actor_session_id="s1")
    human = svc.set_baseline("t1", [{"id": "h1", "title": "人类接管", "criteria": "人类标准"}])
    assert human["baseline"]["version"] == 2
    assert human["baseline"]["source"] == "human" and human["baseline"]["approval_status"] == "approved"
    assert [i["id"] for i in human["items"]] == ["h1"]
    history = {h["version"]: h for h in human["baseline_history"]}
    assert history[1]["source"] == "agent" and history[1]["approval_status"] == "rejected"
    assert history[2]["source"] == "human" and history[2]["approval_status"] == "approved"
    events = human["plan_events"]
    kinds = [e["kind"] for e in events]
    assert "plan.created_by_agent" in kinds
    override = [e for e in events if e["kind"] == "plan.baseline_rejected"][-1]
    assert override["payload"]["reason"] == "superseded_by_human_baseline"
    assert "plan.created" in kinds


@pytest.mark.asyncio
async def test_stage_exit_criteria_snapshot_and_manual_idempotent_stage_generation(tmp_path: Path):
    repo, svc, *_ = _setup(tmp_path)
    svc.set_baseline("t1", _items())
    # 触发点：只保存基线不会自动生成 stage。
    assert svc.get_stage_sync("t1")["has_stage_plan"] is False
    planned = await svc.plan_stages_from_baseline("t1", producer_session_id="s1", reviewer_session_id="s2")
    assert planned["events"][0]["kind"] == "stage.planned"
    bridges = [e for e in planned["plan_events"] if e["kind"] == "plan.stage_generated"]
    assert len(bridges) == 2
    assert {e["payload"]["plan_item_id"] for e in bridges} == {"pi1", "pi2"}
    assert all(e["source"] == "system" and e["caused_by"] == planned["events"][0]["event_id"] for e in bridges)
    assert all(e["payload"]["baseline_id"] and e["payload"]["baseline_version"] == 1 for e in bridges)
    with pytest.raises(StageStateError):
        await svc.plan_stages_from_baseline("t1", producer_session_id="s1", reviewer_session_id="s2")

    sync = svc.get_stage_sync("t1")
    st1 = sync["stages"][0]
    st1_id = st1["stage_id"]
    assert st1["plan_item_id"] == "pi1"
    assert st1["title"] == "实现规划层" and st1["exit_criteria"] == ["单测通过"]

    await svc.submit_artifact_async(
        "t1", st1_id, ref="artifact://st1/v1", summary="v1",
        actor_session_id="s1", request_review=True,
    )
    review_req = [e for e in svc.list_stage_events("t1") if e["kind"] == "review.requested"][-1]
    assert review_req["payload"]["exit_criteria_snapshot"] == ["单测通过"]

    # 审核过程中 agent 迭代甚至接手修订 pi1 的标题/标准，也不得覆盖已生成 stage 的快照。
    revised = svc.propose_plan_item(
        "t1", action="revise", target_item_id="pi1", title="实现规划层 v3",
        criteria="新标准：不得影响进行中审核", actor_session_id="s1", auto_accept=True,
    )
    assert revised["item"]["approval_status"] == "approved"
    sync_after = svc.get_stage_sync("t1")
    st1_after = sync_after["stages"][0]
    assert st1_after["plan_item_id"] == "pi1"
    assert st1_after["title"] == "实现规划层"
    assert st1_after["exit_criteria"] == ["单测通过"]
    review_req_after = [e for e in sync_after["events"] if e["kind"] == "review.requested"][-1]
    assert review_req_after["payload"]["exit_criteria_snapshot"] == ["单测通过"]
    assert review_req_after["seq"] == review_req["seq"]


@pytest.mark.asyncio
async def test_create_task_plan_tool_and_empty_plan_context(tmp_path: Path):
    from types import SimpleNamespace
    from agent_workbench.runtime.task_planning import render_stage_context
    from agent_workbench.tools.task_planning_tools import create_task_plan

    repo, svc, *_ = _setup(tmp_path)
    sync = svc.get_stage_sync("t1")
    plan = svc.get_task_plan("t1")
    ctx_block = render_stage_context(sync, "s1", plan=plan)
    assert "create_task_plan" in ctx_block and "No task baseline exists yet" in ctx_block
    deps = SimpleNamespace(planning=svc, planning_task_id="t1", session_id="s1")
    out = json.loads(await create_task_plan(
        SimpleNamespace(deps=deps),
        items=[{"title": "Agent 工具计划", "criteria": "工具验收"}],
        reason="自主规划",
    ))
    assert out["status"] == "ok" and out["pending_approval"] is True
    assert out["baseline"]["source"] == "agent"
    assert out["baseline"]["approval_status"] == "pending_approval"
    pending_ctx = render_stage_context(svc.get_stage_sync("t1"), "s1", plan=svc.get_task_plan("t1"))
    assert "pending human approval" in pending_ctx


# ---------------------------------------------------------------------------
# 阶段事件与投影
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_stage_pass_unlock_and_task_completed(tmp_path: Path):
    repo, svc, deliveries, escalations, completed = _setup(tmp_path)
    svc.set_baseline("t1", _items())
    planned = await svc.plan_stages("t1", _stages())
    assert [e["kind"] for e in planned["events"]] == ["stage.planned", "stage.unlocked"]
    assert [d["metadata"]["kind"] for d in deliveries] == ["unlock"]
    sync = svc.get_stage_sync("t1")
    assert sync["completed"] is False and sync["has_stage_plan"] is True
    by_id = {s["stage_id"]: s for s in sync["stages"]}
    assert by_id["st1"]["status"] == "unlocked" and by_id["st2"]["status"] == "pending"
    assert by_id["st1"]["seq"] == 1 and by_id["st2"]["seq"] == 2

    sub = await svc.submit_artifact_async(
        "t1", "st1", ref="artifact://st1/v1", summary="done", actor_session_id="s1", request_review=True,
    )
    assert [e["kind"] for e in sub["events"]] == ["artifact.submitted", "review.requested"]
    assert [d["metadata"]["kind"] for d in deliveries] == ["unlock", "review_requested"]
    assert deliveries[-1]["recipient_session_id"] == "s2"
    assert svc.get_stage_sync("t1")["stages"][0]["status"] == "awaiting_review"

    decided = await svc.decide_review_async(
        "t1", "st1", 1, "pass", actor_session_id="s2", actor_source="agent",
    )
    assert [e["kind"] for e in decided["events"]] == ["review.decided", "stage.passed", "stage.unlocked"]
    assert deliveries[-1]["metadata"]["kind"] == "unlock" and deliveries[-1]["metadata"]["stage_id"] == "st2" and deliveries[-1]["recipient_session_id"] == "s1"
    sync = svc.get_stage_sync("t1")
    by_id = {s["stage_id"]: s for s in sync["stages"]}
    assert by_id["st1"]["status"] == "passed" and by_id["st1"]["current_revision"] == 1
    assert len(by_id["st1"]["artifacts"]) == 1 and len(by_id["st1"]["reviews"]) == 1
    assert by_id["st2"]["status"] == "unlocked"
    plan = svc.get_task_plan("t1")
    item_status = {i["id"]: i["status"] for i in plan["items"]}
    assert item_status["pi1"] == "done" and item_status["pi2"] == "in_progress"

    await svc.submit_artifact_async("t1", "st2", ref="artifact://st2/v1", summary="done", actor_session_id="s1", request_review=True)
    final = await svc.decide_review_async("t1", "st2", 1, "pass", actor_session_id="s2", actor_source="agent")
    assert [e["kind"] for e in final["events"]] == ["review.decided", "stage.passed", "task.completed"]
    assert len(completed) == 1
    assert repo.tasks.get("t1").status == "completed"
    sync = svc.get_stage_sync("t1")
    assert sync["completed"] is True
    assert {i["id"]: i["status"] for i in svc.get_task_plan("t1")["items"]} == {"pi1": "done", "pi2": "done"}

    # 从事件流重建投影必须与在线投影等价。
    before = {s["stage_id"]: (s["status"], s["attempt"], s["reject_count"], s["current_revision"], len(s["artifacts"]), len(s["reviews"])) for s in sync["stages"]}
    after_sync = svc.rebuild_projection("t1")
    after = {s["stage_id"]: (s["status"], s["attempt"], s["reject_count"], s["current_revision"], len(s["artifacts"]), len(s["reviews"])) for s in after_sync["stages"]}
    assert after == before
    assert [e["seq"] for e in after_sync["events"]] == list(range(1, len(after_sync["events"]) + 1))


@pytest.mark.asyncio
async def test_revision_lock_stream_version_and_idempotency(tmp_path: Path):
    repo, svc, *_ = _setup(tmp_path)
    svc.set_baseline("t1", _items())
    await svc.plan_stages("t1", _stages())
    first = svc.submit_artifact(
        "t1", "st1", ref="a1", summary="v1", revision=1, actor_session_id="s1", event_id="evt-idem-1",
    )
    assert first["created"] is True
    dup = svc.submit_artifact(
        "t1", "st1", ref="a1", summary="v1", revision=1, actor_session_id="s1", event_id="evt-idem-1",
    )
    assert dup["created"] is False and len(dup["events"]) == 1
    assert len(svc.get_stage_sync("t1")["stages"][0]["artifacts"]) == 1
    # 过期 revision 拒绝
    with pytest.raises(RevisionLockError):
        svc.submit_artifact("t1", "st1", ref="a2", summary="dup", revision=1)
    with pytest.raises(RevisionLockError):
        svc.submit_artifact("t1", "st1", ref="a2", summary="bad expected", expected_revision=0)
    # 乐观并发 expected_stream_version 过期冲突
    with pytest.raises(StreamVersionConflict):
        svc.submit_artifact("t1", "st1", ref="a2", summary="conflict", expected_stream_version=1)
    # 评审只能针对当前 revision
    with pytest.raises(RevisionLockError):
        svc.decide_review("t1", "st1", 2, "pass", actor_session_id="s2", actor_source="agent")
    # agent 评审人必须是 reviewer
    with pytest.raises(StageStateError):
        svc.decide_review("t1", "st1", 1, "pass", actor_session_id="s1", actor_source="agent")
    events = svc.list_stage_events("t1")
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    assert len({e["event_id"] for e in events}) == len(events)
    assert all(e["stream_id"] == "task-t1" for e in events)


@pytest.mark.asyncio
async def test_rework_feedback_history_and_escalation_pause(tmp_path: Path):
    repo, svc, deliveries, escalations, completed = _setup(tmp_path)
    svc.set_baseline("t1", _items())
    await svc.plan_stages("t1", _stages(max_rework=1, max_reject=1))
    await svc.submit_artifact_async("t1", "st1", ref="v1", summary="v1", actor_session_id="s1", request_review=True)
    rw = await svc.decide_review_async(
        "t1", "st1", 1, "rework", actor_session_id="s2", actor_source="agent",
        feedback={"reason": "缺少 rollback 测试", "failed_criteria": ["投影可重建"], "expected_change": "补 rollback 用例"},
    )
    assert [e["kind"] for e in rw["events"]] == ["review.decided", "rework.requested"]
    rework_delivery = deliveries[-1]
    assert rework_delivery["metadata"]["kind"] == "rework" and rework_delivery["metadata"]["stage_id"] == "st1"
    assert "缺少 rollback 测试" in rework_delivery["body"] and "<stage-feedback>" in rework_delivery["body"]
    st1 = svc.get_stage_sync("t1")["stages"][0]
    assert st1["status"] == "reworking" and st1["attempt"] == 1

    # 第二次返工超过 max_rework=1 -> 升级，不投返工
    await svc.submit_artifact_async("t1", "st1", ref="v2", summary="v2", actor_session_id="s1", request_review=True)
    before_deliveries = len(deliveries)
    esc = await svc.decide_review_async(
        "t1", "st1", 2, "rework", actor_session_id="s2", actor_source="agent",
        feedback={"reason": "仍不达标"},
    )
    assert [e["kind"] for e in esc["events"]] == ["review.decided", "stage.escalated"]
    assert len(deliveries) == before_deliveries
    assert len(escalations) == 1 and escalations[0]["reason"] == "max_rework"
    st1 = svc.get_stage_sync("t1")["stages"][0]
    assert st1["status"] == "escalated" and st1["attempt"] == 2
    signals = repo.db.query("SELECT * FROM group_intent_signals WHERE kind='need_info'")
    assert len(signals) == 1 and "st1" in signals[0]["reason"]
    plan = svc.get_task_plan("t1")
    assert {i["id"]: i["status"] for i in plan["items"]}["pi1"] == "blocked"

    # 人工恢复：解锁并清空计数，可重新提交
    resumed = await svc.resume_stage("t1", "st1", actor="user", reason="人工确认继续")
    assert [e["kind"] for e in resumed["events"]] == ["stage.unlocked"]
    st1 = svc.get_stage_sync("t1")["stages"][0]
    assert st1["status"] == "unlocked" and st1["attempt"] == 0 and st1["reject_count"] == 0
    assert deliveries[-1]["metadata"]["kind"] == "unlock" and deliveries[-1]["metadata"]["stage_id"] == "st1" and deliveries[-1]["recipient_session_id"] == "s1"


@pytest.mark.asyncio
async def test_reject_requires_rollback_and_rollback_resets_downstream(tmp_path: Path):
    repo, svc, deliveries, escalations, *_ = _setup(tmp_path)
    svc.set_baseline("t1", _items())
    await svc.plan_stages("t1", _stages(max_reject=1))
    await svc.submit_artifact_async("t1", "st1", ref="v1", summary="v1", request_review=True)
    await svc.decide_review_async("t1", "st1", 1, "pass", actor_source="human")
    await svc.submit_artifact_async("t1", "st2", ref="v1", summary="v1", request_review=True)
    with pytest.raises(StageStateError):
        svc.decide_review("t1", "st2", 1, "reject", feedback={"reason": "无回滚目标"})
    # 无 rollback 的拒绝不应留下半截评审记录（事务回滚）
    assert len(svc.get_stage_sync("t1")["stages"][1]["reviews"]) == 0

    rejected = await svc.decide_review_async(
        "t1", "st2", 1, "reject", rollback_to_stage_id="st1",
        feedback={"reason": "底层接口变更，回到 st1"},
    )
    assert [e["kind"] for e in rejected["events"]] == ["review.decided", "stage.rejected", "stage.rolled_back", "stage.unlocked"]
    by_id = {s["stage_id"]: s for s in svc.get_stage_sync("t1")["stages"]}
    assert by_id["st1"]["status"] == "unlocked" and by_id["st2"]["status"] == "pending"
    assert deliveries[-1]["metadata"]["stage_id"] == "st1" and deliveries[-1]["metadata"]["kind"] == "unlock"


@pytest.mark.asyncio
async def test_reject_over_max_or_replan_escalates(tmp_path: Path):
    repo, svc, deliveries, escalations, _ = _setup(tmp_path)
    svc.set_baseline("t1", _items())
    await svc.plan_stages("t1", _stages(max_reject=0))
    await svc.submit_artifact_async("t1", "st1", ref="v1", summary="v1", request_review=True)
    esc = await svc.decide_review_async(
        "t1", "st1", 1, "reject", rollback_to_stage_id="st1", feedback={"reason": "驳回一次"},
    )
    assert [e["kind"] for e in esc["events"]] == ["review.decided", "stage.escalated"]
    assert escalations[-1]["reason"] == "max_reject"
    assert svc.get_stage_sync("t1")["stages"][0]["status"] == "escalated"

    # 另一任务：replan 无 rollback 直接升级
    repo.tasks.create(Task(id="t2", title="replan", goal="replan", owner_session_id="s1"), session_ids=["s1", "s2"])
    svc.set_baseline("t2", _items())
    await svc.plan_stages("t2", _stages(max_reject=2))
    await svc.submit_artifact_async("t2", "st1", ref="v1", summary="v1", request_review=True)
    replan = await svc.decide_review_async(
        "t2", "st1", 1, "reject", replan=True, feedback={"reason": "需要重规划"},
    )
    assert [e["kind"] for e in replan["events"]] == ["review.decided", "stage.escalated"]
    assert escalations[-1]["reason"] == "replan_requested"


@pytest.mark.asyncio
async def test_parallel_stages_with_explicit_depends_on(tmp_path: Path):
    repo, svc, deliveries, *_ = _setup(tmp_path)
    svc.set_baseline("t1", _items())
    stages = [
        {"stage_id": "p1", "title": "A", "producer_session_id": "s1", "reviewer_session_id": "s2"},
        {"stage_id": "p2", "title": "B", "producer_session_id": "s1", "reviewer_session_id": "s2"},
        {"stage_id": "p3", "title": "C", "producer_session_id": "s1", "reviewer_session_id": "s2", "depends_on": ["p1", "p2"]},
    ]
    planned = await svc.plan_stages("t1", stages)
    assert [e["kind"] for e in planned["events"]] == ["stage.planned", "stage.unlocked", "stage.unlocked"]
    by_id = {s["stage_id"]: s["status"] for s in svc.get_stage_sync("t1")["stages"]}
    assert by_id == {"p1": "unlocked", "p2": "unlocked", "p3": "pending"}

    await svc.submit_artifact_async("t1", "p1", ref="a", summary="a", request_review=True)
    done1 = await svc.decide_review_async("t1", "p1", 1, "pass", actor_source="human")
    assert [e["kind"] for e in done1["events"]] == ["review.decided", "stage.passed"]
    by_id = {s["stage_id"]: s["status"] for s in svc.get_stage_sync("t1")["stages"]}
    assert by_id == {"p1": "passed", "p2": "unlocked", "p3": "pending"}

    await svc.submit_artifact_async("t1", "p2", ref="b", summary="b", request_review=True)
    done2 = await svc.decide_review_async("t1", "p2", 1, "pass", actor_source="human")
    assert [e["kind"] for e in done2["events"]] == ["review.decided", "stage.passed", "stage.unlocked"]
    by_id = {s["stage_id"]: s["status"] for s in svc.get_stage_sync("t1")["stages"]}
    assert by_id == {"p1": "passed", "p2": "passed", "p3": "unlocked"}


@pytest.mark.asyncio
async def test_done_criteria_merge_preserves_existing_behavior(tmp_path: Path):
    repo, svc, deliveries, *_ = _setup(tmp_path)
    svc.set_baseline("t1", _items())
    await svc.plan_stages_from_baseline("t1", producer_session_id="s1", reviewer_session_id="s2")
    stages = svc.get_stage_sync("t1")["stages"]
    assert len(stages) == 2 and stages[1]["depends_on"] == [stages[0]["stage_id"]]

    skipped = await svc.record_artifact_from_done_criteria(
        "t1", session_id="s1", evidence="", satisfied=False, turn_id="turn-1",
    )
    assert skipped["status"] == "skipped"
    assert svc.get_stage_sync("t1")["stages"][0]["status"] == "unlocked"

    merged = await svc.record_artifact_from_done_criteria(
        "t1", session_id="s1", evidence="pytest passed 15", satisfied=True, turn_id="turn-2",
    )
    assert merged["status"] == "submitted"
    assert merged["events"] == ["artifact.submitted", "review.requested"]
    stage = svc.get_stage_sync("t1")["stages"][0]
    assert stage["status"] == "awaiting_review" and stage["current_revision"] == 1
    assert stage["artifacts"][0]["ref"] == "done_criteria"
    # 无阶段计划的任务返回 None，旧 D-1 流程 unaware。
    repo.tasks.create(Task(id="legacy", title="legacy", goal="legacy"), session_ids=[])
    assert await svc.record_artifact_from_done_criteria("legacy", session_id="s1", evidence="x", satisfied=True) is None


@pytest.mark.asyncio
async def test_review_timeout_sweep_and_metrics(tmp_path: Path):
    repo, svc, deliveries, *_ = _setup(tmp_path, constraints={"review_timeout_s": 60})
    svc.set_baseline("t1", _items())
    await svc.plan_stages("t1", _stages())
    await svc.submit_artifact_async("t1", "st1", ref="v1", summary="v1", request_review=True)
    assert await svc.sweep_review_timeouts() == []
    repo.db.execute(
        "UPDATE stage_projection SET updated_at='2020-01-01T00:00:00+00:00' WHERE stage_id='st1'",
    )
    emitted = await svc.sweep_review_timeouts()
    assert len(emitted) == 1 and emitted[0]["stage_id"] == "st1"
    kinds = [e["kind"] for e in svc.list_stage_events("t1")]
    assert kinds[-1] == "stage.awaiting_review_timeout"
    assert deliveries[-1]["metadata"]["kind"] == "review_timeout" and deliveries[-1]["recipient_session_id"] == "s2" and "timed out" in deliveries[-1]["body"]
    m = svc.metrics()
    assert m["awaiting_review"] == 1 and m["events_total"] >= 4


@pytest.mark.asyncio
async def test_http_api_plan_stage_contract_and_409(tmp_path: Path):
    import httpx
    from agent_workbench.api.app import create_app
    from agent_workbench.api.logging_setup import LogHub
    from agent_workbench.api.state import RuntimeState

    repo, pl, deliveries, *_ = _setup(tmp_path)

    class _Svc:
        def task_plan(self, task_id): return pl.get_task_plan(task_id)
        def set_task_baseline(self, task_id, payload, actor="user"):
            return pl.set_baseline(task_id, payload.get("items") or [], locked=bool(payload.get("locked", False)))
        def lock_task_baseline(self, task_id, *, locked, item_id=None, actor="user"):
            return pl.lock_baseline(task_id, locked, item_id=item_id)
        def decide_task_plan_proposal(self, task_id, item_id, *, decision, reason="", actor="user"):
            return pl.decide_plan_proposal(task_id, item_id, decision=decision, reason=reason)
        def decide_task_baseline(self, task_id, *, decision, reason="", actor="user"):
            return pl.decide_agent_baseline(task_id, decision=decision, reason=reason, actor=actor)
        def set_task_plan_settings(self, task_id, payload):
            return pl.set_plan_settings(
                task_id, auto_approve_agent_plan=bool(payload.get("auto_approve_agent_plan")),
            )
        def task_stage_sync(self, task_id): return pl.get_stage_sync(task_id)
        async def set_task_stages(self, task_id, payload, actor="user"):
            if payload.get("from_baseline"):
                return await pl.plan_stages_from_baseline(
                    task_id, producer_session_id=payload.get("producer_session_id"),
                    reviewer_session_id=payload.get("reviewer_session_id"),
                )
            return await pl.plan_stages(task_id, payload.get("stages") or [])
        async def submit_task_artifact(self, task_id, stage_id, payload, actor_session_id=None, actor_source="human"):
            return await pl.submit_artifact_async(
                task_id, stage_id, ref=str(payload.get("ref") or ""), summary=str(payload.get("summary") or ""),
                request_review=bool(payload.get("request_review", True)),
                expected_stream_version=payload.get("expected_stream_version"),
            )
        async def decide_task_stage(self, task_id, stage_id, payload, actor_session_id=None):
            return await pl.decide_review_async(
                task_id, stage_id, int(payload.get("revision", 0)), str(payload.get("decision") or ""),
                feedback=payload.get("feedback"), rollback_to_stage_id=payload.get("rollback_to_stage_id"),
                replan=bool(payload.get("replan", False)),
            )
        async def resume_task_stage(self, task_id, stage_id, *, actor="user", reason="human_resume"):
            return await pl.resume_stage(task_id, stage_id, reason=reason)

    state = RuntimeState(service=_Svc(), hub=None, log=LogHub(tmp_path), token="tok", host="127.0.0.1")
    app = create_app(state)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver", headers={"Authorization": "Bearer tok"}) as client:
        r = await client.put("/tasks/t1/plan/settings", json={"auto_approve_agent_plan": True})
        assert r.status_code == 200 and r.json()["auto_approve_agent_plan"] is True
        r = await client.put("/tasks/t1/plan/settings", json={"auto_approve_agent_plan": False})
        assert r.status_code == 200 and r.json()["auto_approve_agent_plan"] is False
        r = await client.put("/tasks/t1/plan/baseline", json={"items": _items()})
        assert r.status_code == 200
        assert r.json()["baseline"]["version"] == 1
        assert r.json()["baseline"]["source"] == "human"
        r = await client.post("/tasks/t1/plan/lock", json={"locked": True})
        assert r.status_code == 200 and r.json()["locked"] is True
        r = await client.put("/tasks/t1/stages", json={"from_baseline": True, "producer_session_id": "s1", "reviewer_session_id": "s2"})
        assert r.status_code == 200
        body = r.json()
        assert body["stage_sync"]["has_stage_plan"] is True
        assert len(body["stage_sync"]["stages"]) == 2
        st1 = body["stage_sync"]["stages"][0]["stage_id"]
        r = await client.post(f"/tasks/t1/stages/{st1}/artifact", json={"ref": "a1", "summary": "v1", "request_review": True})
        assert r.status_code == 200
        r = await client.post(f"/tasks/t1/stages/{st1}/artifact", json={"ref": "a1", "summary": "dup", "expected_stream_version": 1})
        assert r.status_code == 409
        assert r.json()["detail"]["code"] == "stream_version_conflict"
        r = await client.post(f"/tasks/t1/stages/{st1}/decision", json={"revision": 99, "decision": "pass"})
        assert r.status_code == 400
        r = await client.post(f"/tasks/t1/stages/{st1}/decision", json={"revision": 1, "decision": "rework", "feedback": {"reason": "fix"}})
        assert r.status_code == 200
        r = await client.post(f"/tasks/t1/stages/{st1}/artifact", json={"ref": "a2", "summary": "v2", "request_review": True})
        assert r.status_code == 200
        r = await client.post(f"/tasks/t1/stages/{st1}/decision", json={"revision": 2, "decision": "rework", "feedback": {"reason": "again"}})
        assert r.status_code == 200
        r = await client.post(f"/tasks/t1/stages/{st1}/artifact", json={"ref": "a3", "summary": "v3", "request_review": True})
        assert r.status_code == 200
        r = await client.post(f"/tasks/t1/stages/{st1}/decision", json={"revision": 3, "decision": "rework", "feedback": {"reason": "third"}})
        assert r.status_code == 200
        assert r.json()["stage_sync"]["stages"][0]["status"] == "escalated"
        r = await client.post(f"/tasks/t1/stages/{st1}/decision", json={"revision": 3, "decision": "pass"})
        assert r.status_code == 400  # escalated, cannot review further
        r = await client.post(f"/tasks/t1/stages/{st1}/resume", json={})
        assert r.status_code == 200
        assert r.json()["stage_sync"]["stages"][0]["status"] == "unlocked"
        r = await client.get("/tasks/t1/plan")
        assert r.status_code == 200 and r.json()["locked"] is True
        r = await client.get("/tasks/t1/stages")
        assert r.status_code == 200 and r.json()["stream_version"] >= 4

@pytest.mark.asyncio
async def test_real_event_bus_emit_handles_payload_kind_and_event_id(tmp_path: Path):
    """回归：真实 EventBus.emit(kind, session_id, event_id, **data) 不能被事件字典里的同名字段撞参。"""
    from agent_workbench.runtime.events import EventBus

    bus = EventBus()
    seen = []
    bus.subscribe(lambda event: seen.append(event))
    repo, svc, *_ = _setup(tmp_path, event_bus=bus)
    svc.set_baseline("t1", _items())
    await svc.plan_stages("t1", _stages())
    await svc.submit_artifact_async(
        "t1", "st1", ref="artifact://st1/v1", summary="done",
        actor_session_id="s1", request_review=True,
    )
    kinds = [event.kind for event in seen]
    assert "plan.created" in kinds
    assert "plan.baseline_locked" not in kinds
    assert "stage.planned" in kinds and "stage.unlocked" in kinds
    assert "artifact.submitted" in kinds and "review.requested" in kinds
    created = next(event for event in seen if event.kind == "plan.created")
    assert created.event_id
    assert created.data.get("task_id") == "t1"
    assert "kind" not in created.data


@pytest.mark.asyncio
async def test_http_api_agent_baseline_approval_contract(tmp_path: Path):
    import httpx
    from agent_workbench.api.app import create_app
    from agent_workbench.api.logging_setup import LogHub
    from agent_workbench.api.state import RuntimeState

    repo, pl, *_ = _setup(tmp_path)

    class _Svc:
        def task_plan(self, task_id): return pl.get_task_plan(task_id)
        def save_agent_baseline(self, task_id):
            return pl.create_agent_baseline(
                task_id, [{"title": "Agent 提案", "criteria": "审批后生效"}],
                actor_session_id="s1", reason="自主规划",
            )
        def decide_task_baseline(self, task_id, *, decision, reason="", actor="user"):
            return pl.decide_agent_baseline(task_id, decision=decision, reason=reason, actor=actor)
        def set_task_plan_settings(self, task_id, payload):
            return pl.set_plan_settings(
                task_id, auto_approve_agent_plan=bool(payload.get("auto_approve_agent_plan")),
            )

    svc = _Svc()
    svc.save_agent_baseline("t1")
    state = RuntimeState(service=svc, hub=None, log=LogHub(tmp_path), token="tok", host="127.0.0.1")
    app = create_app(state)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver", headers={"Authorization": "Bearer tok"}) as client:
        r = await client.get("/tasks/t1/plan")
        assert r.status_code == 200
        body = r.json()
        assert body["baseline"]["source"] == "agent"
        assert body["baseline"]["approval_status"] == "pending_approval"
        assert body["items"] == []
        r = await client.post("/tasks/t1/plan/baseline/decision", json={"decision": "accept", "reason": "通过"})
        assert r.status_code == 200
        body = r.json()
        assert body["baseline"]["approval_status"] == "approved"
        assert body["baseline"]["approved_by"] == "user"
        assert body["baseline"]["locked"] is True
        assert len(body["items"]) == 1
        r = await client.post("/tasks/t1/plan/baseline/decision", json={"decision": "accept"})
        assert r.status_code == 400


def _enable_agent_reviewer(repo, svc, approver: str = "s2"):
    return svc.set_plan_settings(
        "t1", approval_policy="agent_reviewer", approver_session_id=approver,
    )


@pytest.mark.asyncio
async def test_agent_reviewer_approval_policy_dispatch_and_decision(tmp_path: Path):
    repo, svc, deliveries, *_ = _setup(tmp_path)
    view = _enable_agent_reviewer(repo, svc)
    assert view["approval_policy"] == "agent_reviewer"
    assert view["approver_session_id"] == "s2"

    created = svc.create_agent_baseline(
        "t1", [{"title": "Agent 自主计划", "criteria": "测试通过"}],
        actor_session_id="s1", reason="需求已明确",
    )
    assert created["pending_approval"] is True
    assert created["review_requested"] is True
    assert created["approver_session_id"] == "s2"
    assert created["delivery"]["recipient_session_id"] == "s2"
    assert "decide_task_baseline" in created["delivery"]["body"]
    baseline = repo.planning.current_baseline("t1")
    assert baseline["approval_status"] == "pending_approval"
    assert baseline["locked"] is False
    kinds = [e["kind"] for e in repo.planning.list_plan_events("t1")]
    assert "plan.created_by_agent" in kinds
    assert "plan.baseline_review_requested" in kinds
    assert svc.is_plan_baseline_approver("t1", "s2") is True
    assert svc.is_plan_baseline_approver("t1", "s1") is False

    # 只有指定审批者（且非提案者）能决定；提案者本人不能自批。
    with pytest.raises(PlanningError, match="只有指定审批会话"):
        svc.decide_agent_baseline("t1", decision="accept", actor_session_id="s1")
    decided = svc.decide_agent_baseline(
        "t1", decision="accept", reason="证据充分", actor_session_id="s2",
    )
    assert decided["decision"] == "accept"
    assert decided["delivery"]["recipient_session_id"] == "s1"
    assert decided["delivery"]["metadata"]["decision"] == "accept"
    result = svc.get_task_plan("t1")
    assert result["baseline"]["approval_status"] == "approved"
    assert result["baseline"]["approved_by"] == "agent"
    assert result["baseline"]["locked"] is True
    assert len(result["items"]) == 1
    last_event = next(
        e for e in reversed(repo.planning.list_plan_events("t1"))
        if e["kind"] == "plan.baseline_approved"
    )
    assert last_event["source"] == "agent"
    assert last_event["actor"] == "s2"
    payload = last_event["payload"]
    assert payload["approved_by"] == "agent"
    assert payload["approver_session_id"] == "s2"
    assert payload["proposer_session_id"] == "s1"
    assert payload["approval_policy"] == "agent_reviewer"
    assert payload["reason"] == "证据充分"
    # 批准后可生成 stage，引用 plan_item_id 稳定对应。
    plan_item_id = result["items"][0]["id"]
    await svc.plan_stages_from_baseline(
        "t1", producer_session_id="s1", reviewer_session_id="s2",
    )
    assert svc.get_stage_sync("t1")["stages"][0]["plan_item_id"] == plan_item_id


@pytest.mark.asyncio
async def test_agent_reviewer_reject_escalate_and_human_veto(tmp_path: Path):
    repo, svc, *_ = _setup(tmp_path)
    _enable_agent_reviewer(repo, svc)
    for attempt in range(2):
        svc.create_agent_baseline(
            "t1", [{"title": f"提案 {attempt}", "criteria": "可验证"}],
            actor_session_id="s1",
        )
        if attempt == 0:
            rejected = svc.decide_agent_baseline(
                "t1", decision="reject", reason="判据不可测", actor_session_id="s2",
            )
            assert rejected["decision"] == "reject"
            assert repo.planning.current_baseline("t1")["approval_status"] == "rejected"
            reject_event = next(
                e for e in reversed(repo.planning.list_plan_events("t1"))
                if e["kind"] == "plan.baseline_rejected"
            )
            assert reject_event["source"] == "agent"
            assert reject_event["payload"]["approver_session_id"] == "s2"
            assert reject_event["payload"]["approved_by"] == ""
        if attempt == 1:
            esc = svc.decide_agent_baseline(
                "t1", decision="escalate", reason="需要人确认范围", actor_session_id="s2",
            )
            assert esc["escalated"] is True
            assert repo.planning.current_baseline("t1")["approval_status"] == "pending_approval"
            kinds = [e["kind"] for e in repo.planning.list_plan_events("t1")]
            assert "plan.baseline_escalated" in kinds
            assert svc.is_plan_baseline_approver("t1", "s2") is False
            with pytest.raises(PlanningError, match="已升级人工"):
                svc.decide_agent_baseline("t1", decision="accept", actor_session_id="s2")
            # 人类保留最终裁决权。
            human = svc.decide_agent_baseline("t1", decision="accept", reason="人工确认")
            assert human["baseline"]["approved_by"] == "user"
            assert human["baseline"]["locked"] is True
            # 人 veto：解锁后可新建人类 v2 基线，agent 原提案仍留在历史中。
            svc.lock_baseline("t1", False)
            v2 = svc.set_baseline("t1", [{"id": "pi-human", "title": "人工新基线", "criteria": "重新界定"}])
            assert v2["baseline"]["version"] == 3
            assert v2["baseline"]["source"] == "human"
            assert len(v2["baseline_history"]) == 3


@pytest.mark.asyncio
async def test_agent_reviewer_requires_readonly_and_non_proposer_approver(tmp_path: Path):
    repo, svc, *_ = _setup(tmp_path)
    # 审批者必须是只读权限；提案者本人不得自审。
    s2 = repo.sessions.get("s2")
    s1 = repo.sessions.get("s1")
    s1.permissions = {"read": True, "write": False, "terminal": False, "dangerous": False}
    repo.sessions.update(s1)
    svc.set_plan_settings("t1", approval_policy="agent_reviewer", approver_session_id="s2")
    with pytest.raises(PlanningError, match="审批者不能是提案者"):
        svc.create_agent_baseline(
            "t1", [{"title": "自审", "criteria": "x"}],
            actor_session_id="s2",
        )
    s2.permissions = {"read": True, "write": True}
    repo.sessions.update(s2)
    with pytest.raises(PlanningError, match="只读"):
        svc.set_plan_settings("t1", approval_policy="agent_reviewer", approver_session_id="s2")


@pytest.mark.asyncio
async def test_requires_human_approval_overrides_auto_and_agent_reviewer(tmp_path: Path):
    repo, svc, *_ = _setup(tmp_path)
    svc.set_plan_settings(
        "t1", approval_policy="auto", requires_human_approval=["baseline"],
    )
    view = svc.get_task_plan("t1")
    assert view["approval_policy"] == "human_only"
    created = svc.create_agent_baseline(
        "t1", [{"title": "即使 auto 也需人批", "criteria": "人工确认"}],
        actor_session_id="s1",
    )
    assert created["pending_approval"] is True
    assert created["auto_approved"] is False
    baseline = repo.planning.current_baseline("t1")
    assert baseline["approval_status"] == "pending_approval"
    # 即使配置了 agent_reviewer 审批者，白名单也强制 human_only，agent 不能审批。
    _enable_agent_reviewer(repo, svc)
    svc.set_plan_settings("t1", requires_human_approval=["baseline"])
    assert svc.get_task_plan("t1")["approval_policy"] == "human_only"
    with pytest.raises(PlanningError, match="不是 agent_reviewer"):
        svc.decide_agent_baseline("t1", decision="accept", actor_session_id="s2")
    human = svc.decide_agent_baseline("t1", decision="accept", reason="人工放行")
    assert human["baseline"]["approval_status"] == "approved"
    assert human["baseline"]["approved_by"] == "user"

    # 兼容旧布尔开关：auto_approve_agent_plan=True 映射到 approval_policy=auto。
    svc.lock_baseline("t1", False)
    svc.set_plan_settings("t1", requires_human_approval=[])
    legacy = svc.set_plan_settings("t1", auto_approve_agent_plan=True)
    assert legacy["approval_policy"] == "auto"
    assert legacy["auto_approve_agent_plan"] is True


@pytest.mark.asyncio
async def test_auto_policy_and_legacy_flag_auto_approve_agent_baseline(tmp_path: Path):
    repo, svc, *_ = _setup(tmp_path)
    svc.set_plan_settings("t1", approval_policy="auto")
    created = svc.create_agent_baseline(
        "t1", [{"title": "可信场景自动生效", "criteria": "自动验收"}],
        actor_session_id="s1",
    )
    assert created["auto_approved"] is True
    assert created["pending_approval"] is False
    baseline = repo.planning.current_baseline("t1")
    assert baseline["approval_status"] == "approved"
    assert baseline["approved_by"] == "auto"
    assert baseline["locked"] is True
    approved = next(
        e for e in reversed(repo.planning.list_plan_events("t1"))
        if e["kind"] == "plan.baseline_approved"
    )
    assert approved["source"] == "system"
    assert approved["payload"]["approved_by"] == "auto"
    assert approved["payload"]["approval_policy"] == "auto"
