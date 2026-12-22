from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace

from agent_workbench.runtime.turn_finalizer import TurnFinalizer


@dataclass
class _ToolCalls:
    cancelled: list[str] = field(default_factory=list)

    def mark_running_as_cancelled(self, session_id: str) -> None:
        self.cancelled.append(session_id)


@dataclass
class _Effects:
    uncertain: list[tuple[str, str]] = field(default_factory=list)

    def mark_turn_uncertain(self, turn_id: str, reason: str) -> None:
        self.uncertain.append((turn_id, reason))


@dataclass
class _Turns:
    finished: list[tuple[str, str, str | None]] = field(default_factory=list)

    def finish(self, turn_id: str, status: str, error: str | None = None) -> None:
        self.finished.append((turn_id, status, error))


@dataclass
class _Repo:
    tool_calls: _ToolCalls = field(default_factory=_ToolCalls)
    external_effects: _Effects = field(default_factory=_Effects)
    turns: _Turns = field(default_factory=_Turns)


class _EventBus:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict]] = []

    def emit(self, kind: str, session_id: str | None = None, **data) -> None:  # noqa: ANN003
        self.events.append((kind, session_id or "", data))


class _Bus:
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


def _host() -> SimpleNamespace:
    return SimpleNamespace(
        repo=_Repo(), event_bus=_EventBus(), bus=_Bus(), session_id="sess_1"
    )


def _turn() -> SimpleNamespace:
    return SimpleNamespace(
        id="turn_1",
        chain_depth=2,
        trace_id="tr_1",
        correlation_id="corr_1",
        causation_id="cause_1",
        root_turn_id="turn_0",
    )


def test_mark_tools_cancelled_and_effects_uncertain():
    host = _host()
    finalizer = TurnFinalizer(host)

    finalizer.mark_tools_cancelled()
    finalizer.mark_effects_uncertain("turn_1", "轮次取消，外部操作结果未知")

    assert host.repo.tool_calls.cancelled == ["sess_1"]
    assert host.repo.external_effects.uncertain == [("turn_1", "轮次取消，外部操作结果未知")]


def test_finish_turn_keeps_status_and_error_text():
    host = _host()
    TurnFinalizer(host).finish_turn("turn_1", "cancelled", error="用户停止")
    assert host.repo.turns.finished == [("turn_1", "cancelled", "用户停止")]


def test_emit_finished_carries_link_fields_and_extras():
    host = _host()
    TurnFinalizer(host).emit_finished(_turn(), SimpleNamespace(collaboration_id="collab_1"), "completed",
                                      error="ok")

    assert len(host.event_bus.events) == 1
    kind, session_id, data = host.event_bus.events[0]
    assert (kind, session_id) == ("turn_finished", "sess_1")
    assert data["turn_id"] == "turn_1"
    assert data["status"] == "completed"
    assert data["collaboration_id"] == "collab_1"
    assert data["chain_depth"] == 2
    assert data["trace_id"] == "tr_1"
    assert data["correlation_id"] == "corr_1"
    assert data["causation_id"] == "cause_1"
    assert data["root_turn_id"] == "turn_0"
    assert data["error"] == "ok"


def test_emit_finished_passes_zero_chain_depth():
    # chain_depth=0 是合法的根轮次，不能被 `or` 之类的写法吞掉
    host = _host()
    turn = _turn()
    turn.chain_depth = 0
    TurnFinalizer(host).emit_finished(turn, SimpleNamespace(collaboration_id=None), "cancelled")
    assert host.event_bus.events[0][2]["chain_depth"] == 0


def test_dispose_delivery_modes():
    host = _host()
    finalizer = TurnFinalizer(host)

    finalizer.dispose_delivery(SimpleNamespace(delivery_id="d1"), "requeue", "预算暂停")
    finalizer.dispose_delivery(SimpleNamespace(delivery_id="d2"), "fail", "用户停止")
    finalizer.dispose_delivery(SimpleNamespace(delivery_id="d3"), "uncertain", "结果未知")

    assert host.bus.requeued == [("d1", "预算暂停")]
    assert host.bus.failed == [("d2", "用户停止")]
    assert host.bus.uncertain == [("d3", "结果未知")]


def test_dispose_delivery_without_delivery_id_is_noop():
    host = _host()
    TurnFinalizer(host).dispose_delivery(SimpleNamespace(delivery_id=None), "fail", "x")
    assert host.bus.failed == [] and host.bus.requeued == [] and host.bus.uncertain == []
