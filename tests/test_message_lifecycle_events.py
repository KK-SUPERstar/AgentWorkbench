"""R3-MSG：Turn 生命周期必须把消息状态写回统一消息，并发出可被前端消费的事件帧。

对应 A11 联调提出的三条后端差异：

1. ``message.cancelled`` 缺 ``message_id``（群组移除路径，见 test_messaging_r3）；
2. 事件帧只有 ``ts``，前端读 ``occurred_at`` 拿不到时间；
3. 后端从不 emit ``message.processing / completed / failed``，状态停在"已投递"。

这里不连模型：直接驱动 ``TurnLifecycle`` 的真实分支，用真实 Repository 与
``conversation_messages`` 表验证状态与事件字段。
"""

from __future__ import annotations

import asyncio

import pytest

from agent_workbench.api.events import EventHub
from agent_workbench.domain.entities import Collaboration, ModelConfig, Session, utc_now
from agent_workbench.messaging.conversations import ConversationStore
from agent_workbench.runtime.events import EventBus, RuntimeEvent
from agent_workbench.runtime.session_worker import SessionWorker, TurnRequest
from agent_workbench.storage.database import Database
from agent_workbench.storage.migrations import apply_migrations
from agent_workbench.storage.repositories import Repository


class _BusStub:
    """收尾路径需要 bus 承接投递处置；这里只记录，不触达调度器。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def requeue(self, delivery_id: str, reason: str, **_kwargs) -> bool:
        self.calls.append(("requeue", delivery_id))
        return True

    def mark_failed(self, delivery_id: str, reason: str, **_kwargs) -> bool:
        self.calls.append(("fail", delivery_id))
        return True

    def mark_uncertain(self, delivery_id: str, reason: str, **_kwargs) -> bool:
        self.calls.append(("uncertain", delivery_id))
        return True


def _env(tmp_path):
    db = Database(tmp_path / "lifecycle.db")
    apply_migrations(db)
    repo = Repository(db)
    model = repo.models.create(ModelConfig(
        id="m1", display_name="Test", provider="deepseek",
        base_url="https://api.deepseek.com", model_id="deepseek-v4-pro",
    ))
    session = repo.sessions.create(Session(
        id="s1", name="S1", model_config_id=model.id, model_snapshot=model.snapshot(),
    ))
    repo.sessions.create(Session(
        id="s2", name="S2", model_config_id=model.id, model_snapshot=model.snapshot(),
    ))
    events = EventBus()
    captured: list[RuntimeEvent] = []
    events.subscribe(captured.append)
    worker = SessionWorker(
        session.id, repo=repo, bus=_BusStub(), event_bus=events,
        conversations=None, credentials=None, manager=None,
        inference_semaphore=asyncio.Semaphore(1),
    )
    return repo, session, worker, captured


def _message_with_delivery(repo, session):
    store = ConversationStore(repo.db)
    conversation_id = store.ensure_conversation("direct", session.id)
    message, _ = store.append(
        conversation_id, sender_id="s2", sender_type="agent",
        content="请处理", source_session_id="s2", status="delivered",
    )
    collab = repo.collaborations.create(Collaboration(
        id="c1", mode="relay", initiator_session_id="s2",
        partner_session_id=session.id, direction="one_way", status="running",
    ))
    repo.db.execute(
        "INSERT INTO deliveries(id, collaboration_id, sender_session_id, recipient_session_id,"
        " source_turn_id, body, status, created_at, message_id) VALUES (?,?,?,?,?,?,?,?,?)",
        ("d1", collab.id, "s2", session.id, "t0", "请处理", "queued", utc_now(), message.id),
    )
    return message


def _status(repo, message_id: str) -> str:
    row = repo.db.query_one("SELECT status FROM conversation_messages WHERE id=?", (message_id,))
    return row["status"]


def _last(captured, kind: str):
    matches = [event for event in captured if event.kind == kind]
    assert matches, f"没有发出 {kind}，实际 {[e.kind for e in captured]}"
    return matches[-1]


def test_turn_start_and_complete_update_message(tmp_path):
    repo, session, worker, captured = _env(tmp_path)
    message = _message_with_delivery(repo, session)

    turn = worker._lifecycle.create_turn(
        TurnRequest(text="hi", trigger="delivery", delivery_id="d1"), session, None
    )

    started = _last(captured, "message.processing")
    assert started.data["message_id"] == message.id
    assert started.data["conversation_id"] == message.conversation_id
    assert started.data["sequence"] == message.sequence
    assert _status(repo, message.id) == "processing"

    worker._lifecycle.finish_completed(
        turn, usage={"total_tokens": 1}, output_message_id="msg_out_1",
    )
    done = _last(captured, "message.completed")
    assert done.data["message_id"] == message.id
    assert done.data["turn_id"] == turn.id
    # EVENT-CONTRACT：message.completed 必须带本轮产出的消息 id。
    assert done.data["output_message_id"] == "msg_out_1"
    assert _status(repo, message.id) == "completed"


def test_user_cancel_marks_message_cancelled(tmp_path):
    repo, session, worker, captured = _env(tmp_path)
    message = _message_with_delivery(repo, session)
    request = TurnRequest(text="hi", trigger="delivery", delivery_id="d1")
    turn = worker._lifecycle.create_turn(request, session, None)

    worker._lifecycle.finalize_cancelled(turn, request)

    event = _last(captured, "message.cancelled")
    assert event.data["message_id"] == message.id
    assert event.data["reason"] == "用户停止"
    assert _status(repo, message.id) == "cancelled"


def test_failure_marks_message_failed(tmp_path):
    repo, session, worker, captured = _env(tmp_path)
    message = _message_with_delivery(repo, session)
    request = TurnRequest(text="hi", trigger="delivery", delivery_id="d1")
    turn = worker._lifecycle.create_turn(request, session, None)

    worker._current_model_config = repo.models.get("m1")
    worker._lifecycle.finalize_error(turn, request, RuntimeError("boom"))

    event = _last(captured, "message.failed")
    assert event.data["message_id"] == message.id
    assert event.data["error"]
    assert _status(repo, message.id) == "failed"


def test_user_turn_without_delivery_emits_no_message_event(tmp_path):
    """普通用户提问没有 message_id，不能发出半条消息帧。"""
    repo, session, worker, captured = _env(tmp_path)
    turn = worker._lifecycle.create_turn(
        TurnRequest(text="hi", trigger="user"), session, None
    )
    worker._lifecycle.finish_completed(turn, usage={})
    assert [e.kind for e in captured if e.kind.startswith("message.")] == []


class _FakeLoop:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def call_soon_threadsafe(self, fn, *args) -> None:
        self.calls.append((fn, args))


class _FakeLog:
    def write(self, *args, **kwargs) -> None:
        return None


def test_ws_frame_carries_occurred_at():
    """契约字段 occurred_at 必须出现在 WS 帧里，ts 保留给老客户端。"""
    loop = _FakeLoop()
    hub = EventHub(EventBus(), loop=loop, log=_FakeLog())
    hub._on_event(RuntimeEvent(kind="message.delivered", session_id="s1", data={"message_id": "m1"}))
    assert loop.calls, "事件没有进入 fanout"
    payload = loop.calls[0][1][0]
    assert payload["occurred_at"]
    assert payload["occurred_at"] == payload["ts"]
    # 前端 _onSocketEvent 只把 frame["data"] 交给消费端，所以 data 里也必须有。
    assert payload["data"]["occurred_at"] == payload["ts"]
    assert payload["data"]["message_id"] == "m1"
