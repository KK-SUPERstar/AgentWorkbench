"""R2.0 — TurnFinalizer 的 Worker 层行为契约。

R1 抽收敛时只搬路径、不改决策，所以这里不测 finalizer 内部小函数，
而是直接驱动 ``SessionWorker._finalize_cancelled`` / ``_finalize_error``，
把「取消 / 预算暂停 / 投递失败 / uncertain / 事件字段」五条语义钉住。
"""

from __future__ import annotations

import asyncio

import pytest

from agent_workbench.domain.entities import Collaboration, ModelConfig, Session
from agent_workbench.messaging.bus import DurableMessageBus
from agent_workbench.runtime.events import EventBus
from agent_workbench.runtime.session_worker import SessionWorker, TurnRequest
from agent_workbench.storage.database import Database
from agent_workbench.storage.migrations import apply_migrations
from agent_workbench.storage.repositories import Repository


class RecordingBus:
    def __init__(self) -> None:
        self.requeued: list[tuple[str, str]] = []
        self.failed: list[tuple[str, str]] = []
        self.uncertain: list[tuple[str, str]] = []

    def requeue(self, delivery_id: str, reason: str, **_kwargs) -> bool:
        self.requeued.append((delivery_id, reason))
        return True

    def mark_failed(self, delivery_id: str, reason: str, **_kwargs) -> bool:
        self.failed.append((delivery_id, reason))
        return True

    def mark_uncertain(self, delivery_id: str, reason: str, **_kwargs) -> bool:
        self.uncertain.append((delivery_id, reason))
        return True


@pytest.fixture()
def env(tmp_path):
    db = Database(tmp_path / "finalizer.db")
    apply_migrations(db)
    repo = Repository(db)
    model = ModelConfig(
        id="m1", display_name="Test", provider="deepseek",
        base_url="https://api.deepseek.com", model_id="deepseek-v4-pro",
    )
    repo.models.create(model)
    session = repo.sessions.create(
        Session(id="s1", name="S1", model_config_id=model.id, model_snapshot=model.snapshot())
    )
    events = EventBus()
    captured: list[object] = []
    events.subscribe(captured.append)
    bus = RecordingBus()
    worker = SessionWorker(
        session.id,
        repo=repo,
        bus=bus,
        event_bus=events,
        conversations=None,
        credentials=None,
        manager=None,
        inference_semaphore=asyncio.Semaphore(1),
    )
    return repo, session, worker, bus, captured


def _turn(repo, session, *, with_tool: bool = False):
    turn = repo.turns.create(
        turn_id="t1", session_id=session.id, trigger="user", chain_depth=1,
        trace_id="tr1", correlation_id="corr1", causation_id="cause1", root_turn_id="t0",
    )
    if with_tool:
        repo.tool_calls.start(
            tool_call_id="tc1", session_id=session.id, turn_id=turn.id,
            call_id="call-1", tool_name="read_file", args={"path": "a.py"},
        )
        # 一个已在跑的外部副作用：取消/失败后必须转成 uncertain，不能留 started
        repo.external_effects.start(
            effect_id="eff1", idempotency_key="eff-key-1", session_id=session.id,
            turn_id=turn.id, tool_name="write_file",
        )
    return turn


def _tool_status(repo, turn_id: str) -> list[str]:
    return [row["status"] for row in repo.db.query("SELECT status FROM tool_calls WHERE turn_id=?", (turn_id,))]


def _effect_rows(repo, turn_id: str) -> list[dict]:
    return list(repo.db.query(
        "SELECT status, error FROM external_effects WHERE turn_id=? ORDER BY created_at", (turn_id,),
    ))


def _kinds(captured) -> list[str]:
    return [event.kind for event in captured]


def _event(captured, kind: str):
    matches = [event for event in captured if event.kind == kind]
    assert matches, f"没有发出 {kind}，实际 {_kinds(captured)}"
    return matches[-1]


def test_user_cancel_keeps_text_semantics(env):
    repo, session, worker, bus, captured = env
    turn = _turn(repo, session)
    request = TurnRequest(text="hi", trigger="user", delivery_id="d1")

    worker._finalize_cancelled(turn, request)

    assert repo.turns.get(turn.id).status == "cancelled"
    assert repo.turns.get(turn.id).error == "用户停止"
    assert repo.sessions.get(session.id).status == "idle"
    assert bus.failed == [("d1", "用户停止，投递未完成")]
    assert bus.requeued == [] and bus.uncertain == []

    finished = _event(captured, "turn_finished")
    assert finished.data["status"] == "cancelled"
    assert finished.data["turn_id"] == turn.id
    assert finished.data["chain_depth"] == 1
    assert "budget_stop" not in finished.data

    notes = [m for m in repo.messages.list(session.id) if m.kind == "note"]
    assert any("本轮已由用户停止" in m.content for m in notes)


def test_budget_stop_pauses_session_and_requeues(env):
    repo, session, worker, bus, captured = env
    turn = _turn(repo, session)
    request = TurnRequest(text="hi", trigger="user", delivery_id="d1")
    worker._budget_stop = True

    worker._finalize_cancelled(turn, request)

    assert repo.turns.get(turn.id).status == "cancelled"
    assert repo.turns.get(turn.id).error == "任务预算在轮次内达到上限，已暂停"
    assert repo.sessions.get(session.id).status == "paused"
    assert bus.requeued == [("d1", "任务预算暂停，等待恢复")]
    assert bus.failed == []
    # 标志必须被消费掉，否则下一次取消会被误判成预算暂停
    assert worker._budget_stop is False

    finished = _event(captured, "turn_finished")
    assert finished.data["budget_stop"] is True


def test_cancel_marks_tools_and_effects(env):
    repo, session, worker, bus, captured = env
    turn = _turn(repo, session, with_tool=True)
    request = TurnRequest(text="hi", trigger="user")

    worker._finalize_cancelled(turn, request)

    assert _tool_status(repo, turn.id) == ["cancelled"]
    effects = _effect_rows(repo, turn.id)
    assert effects and effects[0]["status"] == "uncertain"
    assert "轮次取消，外部操作结果未知" in effects[0]["error"]


def test_error_with_tool_rows_is_uncertain_and_failed(env):
    repo, session, worker, bus, captured = env
    turn = _turn(repo, session, with_tool=True)
    request = TurnRequest(text="hi", trigger="user", delivery_id="d1")

    worker._finalize_error(turn, request, RuntimeError("boom"))

    row = repo.turns.get(turn.id)
    assert row.status == "failed"
    errors = repo.turn_errors.list_by_turn(turn.id)
    assert len(errors) == 1
    assert errors[0]["payload"]["turn_status"] == "failed"
    assert errors[0]["payload"]["turn_id"] == turn.id
    assert errors[0]["payload"]["chain"]

    assert bus.uncertain and bus.uncertain[0][0] == "d1"
    assert bus.failed == []
    assert repo.sessions.get(session.id).status == "failed"

    finished = _event(captured, "turn_finished")
    assert finished.data["status"] == "failed"
    assert finished.data["error_category"]
    assert finished.data["retryable"] in (True, False)


def test_error_without_tool_rows_fails_delivery(env):
    repo, session, worker, bus, captured = env
    turn = _turn(repo, session)
    request = TurnRequest(text="hi", trigger="user", delivery_id="d1")

    worker._finalize_error(turn, request, RuntimeError("boom"))

    assert bus.failed and bus.failed[0][0] == "d1"
    assert bus.uncertain == []


def test_error_is_idempotent_across_double_finalize(env):
    repo, session, worker, bus, captured = env
    turn = _turn(repo, session)
    request = TurnRequest(text="hi", trigger="user", delivery_id="d1")

    worker._finalize_error(turn, request, RuntimeError("boom"))
    worker._finalize_error(turn, request, RuntimeError("boom"))

    assert len(repo.turn_errors.list_by_turn(turn.id)) == 1
    assert len(bus.failed) == 1
    assert _kinds(captured).count("turn_finished") == 1


def test_cancelled_error_delegates_to_cancel_path(env):
    repo, session, worker, bus, captured = env
    turn = _turn(repo, session)
    request = TurnRequest(text="hi", trigger="user", delivery_id="d1")

    worker._finalize_error(turn, request, asyncio.CancelledError())

    assert repo.turns.get(turn.id).status == "cancelled"
    assert repo.turns.get(turn.id).error == "用户停止"
    assert bus.failed == [("d1", "用户停止，投递未完成")]


def test_partial_text_is_persisted_once_and_marked_interrupted(env):
    repo, session, worker, bus, captured = env
    turn = _turn(repo, session)
    request = TurnRequest(text="hi", trigger="user", delivery_id="d1")
    worker._partial_text.append("半截回答")

    worker._finalize_error(turn, request, TimeoutError("read timeout"))

    assistant = [m for m in repo.messages.list(session.id) if m.role == "assistant"]
    assert len(assistant) == 1
    assert assistant[0].metadata["interrupted"] is True
    assert assistant[0].metadata["partial"] is True
    assert repo.turns.get(turn.id).status in ("interrupted", "failed")


def test_finalize_failed_wrapper_still_delegates(env):
    repo, session, worker, bus, captured = env
    turn = _turn(repo, session)
    request = TurnRequest(text="hi", trigger="user")

    worker._finalize_failed(turn, request, RuntimeError("boom"))

    assert repo.turn_errors.list_by_turn(turn.id)


@pytest.mark.asyncio
async def test_duplicate_empty_wakes_do_not_create_turns(env):
    repo, session, _unused_worker, _unused_bus, _unused_captured = env
    real_bus = DurableMessageBus(repo, EventBus())
    worker = SessionWorker(
        session.id,
        repo=repo,
        bus=real_bus,
        event_bus=EventBus(),
        conversations=None,
        credentials=None,
        manager=None,
        inference_semaphore=asyncio.Semaphore(1),
    )
    worker.start()
    try:
        for _ in range(20):
            worker.wake_delivery()
        for _ in range(200):
            if worker.pending_count == 0 and worker.current_turn_id is None:
                break
            await asyncio.sleep(0.01)
        assert worker.pending_count == 0
        assert worker.current_turn_id is None
        assert repo.db.scalar(
            "SELECT COUNT(*) FROM turns WHERE session_id=?", (session.id,)
        ) == 0
        assert repo.sessions.get(session.id).status == "idle"
    finally:
        await worker.shutdown()


@pytest.mark.asyncio
async def test_stopped_collaboration_delivery_is_rejected_without_turn(env):
    repo, session, _unused_worker, _unused_bus, _unused_captured = env
    sender = repo.sessions.create(Session(
        id="s2",
        name="S2",
        model_config_id=session.model_config_id,
        model_snapshot=session.model_snapshot,
    ))
    repo.collaborations.create(Collaboration(
        id="c1",
        mode="relay",
        initiator_session_id=sender.id,
        partner_session_id=session.id,
        direction="two_way",
        status="running",
        max_deliveries=10,
    ))
    delivery, reason = repo.deliveries.enqueue_checked(
        delivery_id="d-stopped",
        collaboration_id="c1",
        sender_session_id=sender.id,
        recipient_session_id=session.id,
        source_turn_id="t-source",
        causation_id="cause-stopped",
        body="late message",
    )
    assert delivery is not None and reason == "ok"
    repo.collaborations.update_status("c1", "ended", reason="测试停止")

    real_bus = DurableMessageBus(repo, EventBus())
    worker = SessionWorker(
        session.id,
        repo=repo,
        bus=real_bus,
        event_bus=EventBus(),
        conversations=None,
        credentials=None,
        manager=None,
        inference_semaphore=asyncio.Semaphore(1),
    )
    worker.start()
    try:
        worker.wake_delivery()
        for _ in range(200):
            current = repo.deliveries.get("d-stopped")
            if current is not None and current.status == "failed":
                break
            await asyncio.sleep(0.01)

        current = repo.deliveries.get("d-stopped")
        assert current is not None
        assert current.status == "failed"
        assert current.attempt_count == 1
        assert "协作不存在或已停止" in (current.error or "")
        assert repo.db.scalar(
            "SELECT COUNT(*) FROM turns WHERE session_id=?", (session.id,)
        ) == 0
        assert repo.sessions.get(session.id).status == "idle"
        assert repo.deliveries.claim_next(session.id) is None
    finally:
        await worker.shutdown()

