from __future__ import annotations

import asyncio

import pytest

from agent_workbench.domain.entities import Collaboration, ModelConfig, Session, Task, Turn
from agent_workbench.runtime.budget import (
    BudgetExceeded,
    BudgetReport,
    TaskBudgetService,
    clear_budget_limits,
    raise_budget_limits,
)
from agent_workbench.runtime.conversation import ConversationManager
from agent_workbench.runtime.events import EventBus
from agent_workbench.runtime.manager import RuntimeManager
from agent_workbench.runtime.memory import MemoryService
from agent_workbench.runtime.side_effects import (
    SideEffectManager,
    is_read_only_command,
)
from agent_workbench.security.credentials import CredentialStore
from agent_workbench.storage.database import Database
from agent_workbench.storage.migrations import MIGRATIONS, apply_migrations, current_version
from agent_workbench.storage.repositories import Repository


@pytest.fixture()
def repo(tmp_path):
    db = Database(tmp_path / "test.db")
    apply_migrations(db)
    return Repository(db)


def make_model() -> ModelConfig:
    return ModelConfig(
        id="m1", display_name="Test", provider="deepseek",
        base_url="https://api.deepseek.com", model_id="deepseek-v4-pro",
    )


def make_session(model: ModelConfig) -> Session:
    return Session(
        id="s1", name="S1", model_config_id=model.id, model_snapshot=model.snapshot(),
        workspace_path=None, permissions={"read": True, "write": False, "terminal": False, "dangerous": False},
    )


def test_migration_version(repo):
    assert current_version(repo.db) == max(version for version, _ in MIGRATIONS)


def test_task_turn_delivery_are_separate(repo):
    model = repo.models.create(make_model())
    s1 = repo.sessions.create(make_session(model))
    s2 = repo.sessions.create(Session(id="s2", name="S2", model_config_id=model.id, model_snapshot=model.snapshot()))
    task = repo.tasks.create(Task(
        id="task1", title="库存模块", goal="实现库存模块", status="running",
        owner_session_id=s1.id, budget={"max_turns": 10},
    ), [s1.id, s2.id])
    assert repo.tasks.get(task.id).title == "库存模块"
    assert repo.tasks.sessions(task.id) == [s1.id, s2.id]

    collab = repo.collaborations.create(Collaboration(
        id="c1", mode="relay", initiator_session_id=s1.id, partner_session_id=s2.id,
        direction="two_way", status="running", task_id=task.id,
    ))
    turn = repo.turns.create(
        turn_id="turn1", session_id=s1.id, trigger="user", collaboration_id=collab.id,
        task_id=task.id, status="completed",
    )
    delivery, _ = repo.deliveries.enqueue_checked(
        delivery_id="d1", collaboration_id=collab.id, sender_session_id=s1.id,
        recipient_session_id=s2.id, source_turn_id=turn.id, causation_id=turn.id,
        body="next", task_id=task.id,
    )
    assert turn.task_id == task.id
    assert delivery is not None and delivery.task_id == task.id
    assert repo.tasks.set_status(task.id, "paused").status == "paused"
    assert repo.tasks.set_status(task.id, "completed", finished=True).finished_at


def test_model_and_session_crud(repo):
    model = repo.models.create(make_model())
    assert repo.models.count() == 1
    session = repo.sessions.create(make_session(model))
    assert repo.sessions.get(session.id).name == "S1"
    session.name = "renamed"
    repo.sessions.update(session)
    assert repo.sessions.get(session.id).name == "renamed"
    with pytest.raises(ValueError):
        repo.models.delete(model.id)
    repo.sessions.delete(session.id)
    repo.models.delete(model.id)
    assert repo.models.count() == 0


def test_turn_and_message_sequence(repo):
    model = repo.models.create(make_model())
    session = repo.sessions.create(make_session(model))
    t1 = repo.turns.create(turn_id="t1", session_id=session.id, trigger="user")
    t2 = repo.turns.create(turn_id="t2", session_id=session.id, trigger="user")
    assert (t1.seq, t2.seq) == (1, 2)
    repo.messages.add(message_id="m1", session_id=session.id, turn_id=t1.id, role="user", kind="text", content="hi")
    repo.messages.add(message_id="m2", session_id=session.id, turn_id=t1.id, role="assistant", kind="text", content="hello")
    assert [m.content for m in repo.messages.list(session.id)] == ["hi", "hello"]


def test_delivery_dedupe_and_budget(repo):
    model = repo.models.create(make_model())
    s1 = repo.sessions.create(make_session(model))
    s2 = Session(id="s2", name="S2", model_config_id=model.id, model_snapshot=model.snapshot())
    repo.sessions.create(s2)
    collab = repo.collaborations.create(Collaboration(
        id="c1", mode="relay", initiator_session_id=s1.id, partner_session_id=s2.id,
        direction="two_way", status="running", max_deliveries=1,
    ))
    d, reason = repo.deliveries.enqueue_checked(
        delivery_id="d1", collaboration_id=collab.id, sender_session_id=s1.id,
        recipient_session_id=s2.id, source_turn_id="t1", causation_id="t1", body="hi",
    )
    assert d is not None and reason == "ok"
    dup, reason = repo.deliveries.enqueue_checked(
        delivery_id="d2", collaboration_id=collab.id, sender_session_id=s1.id,
        recipient_session_id=s2.id, source_turn_id="t1", causation_id="t1", body="hi again",
    )
    assert dup is None and "重复" in reason
    over, reason = repo.deliveries.enqueue_checked(
        delivery_id="d3", collaboration_id=collab.id, sender_session_id=s1.id,
        recipient_session_id=s2.id, source_turn_id="t2", causation_id="t2", body="next",
    )
    assert over is None and "最大" in reason
    assert repo.collaborations.get(collab.id).status == "ended"


def test_recover_running_delivery_to_uncertain(repo):
    model = repo.models.create(make_model())
    s1 = repo.sessions.create(make_session(model))
    s2 = repo.sessions.create(Session(id="s2", name="S2", model_config_id=model.id, model_snapshot=model.snapshot()))
    repo.collaborations.create(Collaboration(
        id="c1", mode="relay", initiator_session_id=s1.id, partner_session_id=s2.id,
        direction="two_way", status="running", max_deliveries=10,
    ))
    repo.deliveries.enqueue_checked(
        delivery_id="d1", collaboration_id="c1", sender_session_id=s1.id,
        recipient_session_id=s2.id, source_turn_id="t1", causation_id="t1", body="hi",
    )
    claimed = repo.deliveries.claim_next(s2.id)
    assert claimed is not None
    assert repo.deliveries.recover_startup() == 1
    assert repo.deliveries.get("d1").status == "uncertain"


def test_uncertain_delivery_requires_manual_action(repo):
    model = repo.models.create(make_model())
    s1 = repo.sessions.create(make_session(model))
    s2 = repo.sessions.create(Session(id="s2", name="S2", model_config_id=model.id, model_snapshot=model.snapshot()))
    repo.collaborations.create(Collaboration(
        id="c1", mode="relay", initiator_session_id=s1.id, partner_session_id=s2.id,
        direction="two_way", status="running", max_deliveries=10,
    ))
    repo.deliveries.enqueue_checked(
        delivery_id="d1", collaboration_id="c1", sender_session_id=s1.id,
        recipient_session_id=s2.id, source_turn_id="t1", causation_id="t1", body="hi",
    )
    repo.deliveries.claim_next(s2.id)
    repo.deliveries.recover_startup()
    assert [d.id for d in repo.recovery.list_uncertain()] == ["d1"]

    # An uncertain delivery is not picked up automatically.
    assert repo.deliveries.claim_next(s2.id) is None
    delivery, reason = repo.recovery.resolve("d1", "requeue")
    assert delivery is not None and reason == "ok"
    assert delivery.status == "queued"
    assert repo.recovery.actions("d1")[0].action == "requeue"
    assert repo.deliveries.claim_next(s2.id).id == "d1"


def _two_session_collaboration(repo, *, collaboration_id="c1", max_deliveries=100):
    model = repo.models.create(make_model())
    sender = repo.sessions.create(make_session(model))
    recipient = repo.sessions.create(Session(
        id="s2", name="S2", model_config_id=model.id, model_snapshot=model.snapshot()
    ))
    repo.collaborations.create(Collaboration(
        id=collaboration_id, mode="relay", initiator_session_id=sender.id,
        partner_session_id=recipient.id, direction="two_way", status="running",
        max_deliveries=max_deliveries,
    ))
    return sender, recipient


def test_duplicate_causation_wakes_delivery_only_once(repo):
    sender, recipient = _two_session_collaboration(repo)

    first, reason = repo.deliveries.enqueue_checked(
        delivery_id="d0", collaboration_id="c1", sender_session_id=sender.id,
        recipient_session_id=recipient.id, source_turn_id="turn-0",
        causation_id="same-causation", body="wake",
    )
    assert first is not None and reason == "ok"

    for index in range(1, 25):
        duplicate, duplicate_reason = repo.deliveries.enqueue_checked(
            delivery_id=f"d{index}", collaboration_id="c1", sender_session_id=sender.id,
            recipient_session_id=recipient.id, source_turn_id=f"turn-{index}",
            causation_id="same-causation", body="duplicate wake",
        )
        assert duplicate is None
        assert duplicate_reason == "重复投递已忽略"

    assert repo.db.scalar("SELECT COUNT(*) FROM deliveries") == 1
    claimed = repo.deliveries.claim_next(recipient.id)
    assert claimed is not None and claimed.id == "d0"
    # 重复唤醒只能看到已 claim 的投递，不能再次创建可执行投递。
    assert repo.deliveries.claim_next(recipient.id) is None


def test_stale_attempt_cannot_finalize_reclaimed_delivery(repo):
    sender, recipient = _two_session_collaboration(repo)
    repo.deliveries.enqueue_checked(
        delivery_id="d1", collaboration_id="c1", sender_session_id=sender.id,
        recipient_session_id=recipient.id, source_turn_id="t1", causation_id="t1",
        body="hi",
    )

    first_claim = repo.deliveries.claim_next(recipient.id)
    assert first_claim is not None and first_claim.attempt_count == 1
    assert repo.deliveries.recover_startup() == 1
    assert repo.deliveries.retry_failed("d1") is True

    second_claim = repo.deliveries.claim_next(recipient.id)
    assert second_claim is not None and second_claim.attempt_count == 2

    # 旧进程/旧 Turn 晚到的 completed/failed/requeue 都不能覆盖新 attempt。
    assert repo.deliveries.mark_completed("d1", expected_attempt=1) is False
    assert repo.deliveries.mark_failed(
        "d1", "late failure", expected_attempt=1
    ) is False
    assert repo.deliveries.requeue("d1", "late requeue", expected_attempt=1) is False
    current = repo.deliveries.get("d1")
    assert current.status == "claimed"
    assert current.attempt_count == 2
    assert current.error is None

    assert repo.deliveries.mark_completed("d1", expected_attempt=2) is True
    assert repo.deliveries.get("d1").status == "completed"
    # 终态仍然不可被旧回执覆盖。
    assert repo.deliveries.mark_failed(
        "d1", "after completion", expected_attempt=2
    ) is False
    assert repo.deliveries.get("d1").status == "completed"


@pytest.mark.asyncio
async def test_side_effect_reuses_only_same_delivery_and_never_blocks_new_work(repo):
    model = repo.models.create(make_model())
    session = repo.sessions.create(make_session(model))
    task = repo.tasks.create(Task(
        id="task1", title="幂等", goal="test", status="running",
        owner_session_id=session.id, budget={},
    ), [session.id])
    bus = EventBus()
    first = SideEffectManager(
        repo, bus, session_id=session.id, turn_id="turn1", task_id=task.id, delivery_id="d1",
    )
    args = {"path": "out.txt", "content": "stable"}
    first.reserve("write_file", args, "call1")
    decision = await first.begin("write_file", args)
    assert decision.action == "execute"
    first.finish(decision.key, status="succeeded", result='{"status":"success"}', error=None)

    # A new delivery is a new user/agent operation: same arguments must run.
    second = SideEffectManager(
        repo, bus, session_id=session.id, turn_id="turn2", task_id=task.id, delivery_id="d2",
    )
    second.reserve("write_file", args, "call2")
    fresh = await second.begin("write_file", args)
    assert fresh.action == "execute"

    # The exact same delivery replaying the same call may reuse the file result
    # (the tool itself still re-validates the file contents).
    replay = SideEffectManager(
        repo, bus, session_id=session.id, turn_id="turn1", task_id=task.id, delivery_id="d1",
    )
    replay.reserve("write_file", args, "call3")
    reused = await replay.begin("write_file", args)
    assert reused.action == "reuse"
    assert reused.result == '{"status":"success"}'

    # A successful non-read-only command does not block a later intentional
    # retry (for example: edit code, run pytest again).
    unsafe = {"command": "$x = 1; Add-Content a.log $x", "retry_safe": False}
    unsafe_manager = SideEffectManager(
        repo, bus, session_id=session.id, turn_id="turn3", task_id=task.id, delivery_id="d3",
    )
    unsafe_manager.reserve("run_command", unsafe, "call4")
    first_run = await unsafe_manager.begin("run_command", unsafe)
    assert first_run.action == "execute"
    unsafe_manager.finish(first_run.key, status="succeeded", result='{"status":"success"}', error=None)
    retry = SideEffectManager(
        repo, bus, session_id=session.id, turn_id="turn4", task_id=task.id, delivery_id="d3",
    )
    retry.reserve("run_command", unsafe, "call5")
    rerun = await retry.begin("run_command", unsafe)
    assert rerun.action == "execute"


@pytest.mark.asyncio
async def test_parallel_same_command_waits_then_runs_again(repo):
    model = repo.models.create(make_model())
    session = repo.sessions.create(make_session(model))
    task = repo.tasks.create(Task(
        id="task1", title="并行命令", goal="test", status="running",
        owner_session_id=session.id, budget={},
    ), [session.id])
    bus = EventBus()
    args = {"command": "pytest -q", "retry_safe": True}
    first = SideEffectManager(
        repo, bus, session_id=session.id, turn_id="turn1", task_id=task.id, delivery_id="d1",
    )
    first.reserve("run_command", args, "call1")
    decision = await first.begin("run_command", args)
    assert decision.action == "execute"

    second = SideEffectManager(
        repo, bus, session_id=session.id, turn_id="turn1", task_id=task.id, delivery_id="d1",
    )
    second.reserve("run_command", args, "call2")

    async def settle_first():
        await asyncio.sleep(0.1)
        first.finish(decision.key, status="succeeded", result='{"status":"success"}', error=None)

    settle = asyncio.create_task(settle_first())
    rerun = await second.begin("run_command", args)
    await settle
    assert rerun.action == "execute"
    assert rerun.key == decision.key


@pytest.mark.asyncio
async def test_side_effect_pending_match_ignores_adapter_default(repo):
    model = repo.models.create(make_model())
    session = repo.sessions.create(make_session(model))
    task = repo.tasks.create(Task(
        id="task1", title="参数归一", goal="test", status="running",
        owner_session_id=session.id, budget={},
    ), [session.id])
    manager = SideEffectManager(
        repo, EventBus(), session_id=session.id, turn_id="turn1",
        task_id=task.id, delivery_id="d1",
    )
    streamed_args = {"command": "echo stable", "timeout": 10}
    manager.reserve("run_command", streamed_args, "call1")
    decision = await manager.begin(
        "run_command", {**streamed_args, "retry_safe": False},
    )
    assert decision.action == "execute"
    effects = [e for e in repo.external_effects.list_by_delivery("d1")]
    assert len(effects) == 1


def test_budget_zero_limit_is_enforced(repo):
    model = repo.models.create(make_model())
    session = repo.sessions.create(make_session(model))
    task = repo.tasks.create(Task(
        id="task1", title="零预算", goal="test", status="running",
        owner_session_id=session.id, budget={"max_tool_calls": 0},
    ), [session.id])
    report = TaskBudgetService(repo).evaluate(task.id)
    assert report is not None and report.blocked
    assert {item.kind for item in report.exceeded} == {"max_tool_calls"}


def test_budget_provisional_usage_blocks_mid_turn(repo):
    model = repo.models.create(make_model())
    session = repo.sessions.create(make_session(model))
    task = repo.tasks.create(Task(
        id="task1", title="轮内预算", goal="test", status="running",
        owner_session_id=session.id, budget={"max_model_calls": 2},
    ), [session.id])
    service = TaskBudgetService(repo)
    assert not service.evaluate(task.id).blocked
    mid = service.evaluate(task.id, provisional={"model_calls": 2})
    assert mid is not None and mid.blocked
    assert mid.exceeded[0].kind == "max_model_calls"


def test_effect_finish_preserves_first_result_and_reopen_clears(repo):
    model = repo.models.create(make_model())
    session = repo.sessions.create(make_session(model))
    effect = repo.external_effects.start(
        effect_id="fx1", idempotency_key="k1", session_id=session.id,
        tool_name="write_file", policy="local_cache",
    )
    repo.external_effects.finish(
        idempotency_key=effect.idempotency_key, status="succeeded", result="first",
    )
    repo.external_effects.finish(
        idempotency_key=effect.idempotency_key, status="succeeded", result="second",
    )
    assert repo.external_effects.get_by_key("k1").result_json == "first"
    repo.external_effects.reopen("k1", "retry")
    assert repo.external_effects.get_by_key("k1").result_json is None
    repo.external_effects.finish(
        idempotency_key="k1", status="succeeded", result="third",
    )
    assert repo.external_effects.get_by_key("k1").result_json == "third"

    repo.external_effects.start(
        effect_id="fx2", idempotency_key="k2", session_id=session.id,
        tool_name="run_command", policy="uncertain_only",
    )
    repo.external_effects.finish(
        idempotency_key="k2", status="uncertain", error="结果未知",
    )
    repo.external_effects.finish(
        idempotency_key="k2", status="failed", error="guard blocked",
    )
    assert repo.external_effects.get_by_key("k2").status == "uncertain"


def test_task_usage_and_budget(repo):
    model = repo.models.create(make_model())
    session = repo.sessions.create(make_session(model))
    task = repo.tasks.create(Task(
        id="task1", title="预算", goal="test", status="running",
        owner_session_id=session.id,
        budget={"max_tokens": 100, "max_model_calls": 2, "max_tool_calls": 1},
    ), [session.id])
    turn = repo.turns.create(
        turn_id="t1", session_id=session.id, trigger="user", task_id=task.id,
        status="completed",
    )
    repo.turns.finish(turn.id, "completed", usage={
        "input_tokens": 60, "output_tokens": 40, "requests": 2, "tool_calls": 1,
    })
    repo.tool_calls.start(
        tool_call_id="tc1", session_id=session.id, turn_id=turn.id,
        call_id="call1", tool_name="write_file", args={"path": "x"}, task_id=task.id,
    )
    usage = repo.tasks.usage(task.id)
    assert usage["total_tokens"] == 100
    assert usage["model_calls"] == 2
    assert usage["tool_calls"] == 1

    report = TaskBudgetService(repo).evaluate(task.id)
    assert report is not None and report.blocked
    assert {item.kind for item in report.exceeded} == {
        "max_tokens", "max_model_calls", "max_tool_calls",
    }


def test_dynamic_readonly_commands_never_touch_effect_ledger(repo):
    model = repo.models.create(make_model())
    session = repo.sessions.create(make_session(model))
    manager = SideEffectManager(
        repo, EventBus(), session_id=session.id, turn_id="turn1",
        task_id=None, delivery_id=None,
    )

    assert is_read_only_command("git status --porcelain=v1 -b")
    assert is_read_only_command("git diff -- src/app.py")
    assert is_read_only_command("Get-ChildItem -Force")
    assert is_read_only_command("Get-Content README.md")
    assert not is_read_only_command("echo x > out.txt")
    assert not is_read_only_command("git status | Out-File status.txt")
    assert not is_read_only_command("python -m pytest -q")

    for command in ("git status", "git diff", "Get-ChildItem", "Get-Content README.md"):
        assert manager.reserve("run_command", {"command": command}, "call1") is None
        assert asyncio.run(manager.begin("run_command", {"command": command})) is None
    rows = repo.db.query("SELECT * FROM external_effects")
    assert rows == []


def test_budget_limits_can_be_raised_or_cleared_and_never_permanently_overridden(repo):
    model = repo.models.create(make_model())
    session = repo.sessions.create(make_session(model))
    task = repo.tasks.create(Task(
        id="task1", title="预算处置", goal="test", status="paused",
        owner_session_id=session.id,
        budget={"max_tokens": 100, "max_tool_calls": 20},
        progress={"budget_override": True, "budget_blocked": True},
    ), [session.id])
    turn = repo.turns.create(
        turn_id="t1", session_id=session.id, trigger="user", task_id=task.id,
        status="completed",
    )
    repo.turns.finish(turn.id, "completed", usage={
        "input_tokens": 90, "output_tokens": 10, "requests": 1, "tool_calls": 0,
    })
    service = TaskBudgetService(repo)
    report = service.evaluate(task.id)
    assert report is not None and report.blocked
    assert report.limits == {"max_tokens": 100.0, "max_tool_calls": 20.0}

    report.exceeded = [BudgetExceeded("max_tokens", 100, 150, "Token")]
    raised = raise_budget_limits(task, report, 50)
    assert raised["max_tokens"] >= 150
    assert raised["max_tool_calls"] == 20
    cleared = clear_budget_limits(task)
    assert cleared == {}


@pytest.mark.asyncio
async def test_runtime_budget_action_raises_limits_and_resumes(repo, tmp_path):
    model = repo.models.create(make_model())
    session = repo.sessions.create(make_session(model))
    task = repo.tasks.create(Task(
        id="task1", title="预算处置", goal="test", status="paused",
        owner_session_id=session.id,
        budget={"max_tokens": 100, "max_tool_calls": 20},
        progress={"budget_override": True, "budget_blocked": True},
    ), [session.id])
    turn = repo.turns.create(
        turn_id="t1", session_id=session.id, trigger="user", task_id=task.id,
        status="completed",
    )
    repo.turns.finish(turn.id, "completed", usage={
        "input_tokens": 90, "output_tokens": 10, "requests": 1, "tool_calls": 0,
    })
    runtime = RuntimeManager(
        repo=repo,
        credentials=CredentialStore(repo.secrets),
        event_bus=EventBus(),
        conversations=ConversationManager(tmp_path / "conversations.db"),
        memory=MemoryService(tmp_path / "memory.db", project_id="test"),
    )
    updated = await runtime.resume_task_with_budget(task.id, percent=50)
    assert updated.status == "running"
    assert updated.budget["max_tokens"] >= 150
    assert not updated.progress.get("budget_blocked")
    assert not updated.progress.get("budget_override")
    assert repo.db.query("SELECT * FROM budget_events WHERE task_id=?", (task.id,))

    cleared = await runtime.resume_task_without_budget(task.id)
    assert cleared.budget == {}
    assert not cleared.progress.get("budget_blocked")
