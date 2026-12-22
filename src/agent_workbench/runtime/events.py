from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Protocol

from agent_workbench.domain.entities import utc_now
from agent_workbench.utils.ids import new_id


class EventJournal(Protocol):
    def accepts(self, kind: str) -> bool: ...

    def append(
        self,
        *,
        event_id: str,
        kind: str,
        session_id: str | None,
        collaboration_id: str | None = None,
        turn_id: str | None = None,
        task_id: str | None = None,
        status: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> int | None: ...


@dataclass(frozen=True)
class RuntimeEvent:
    kind: str
    session_id: str | None = None
    data: dict[str, Any] = field(default_factory=dict)
    timestamp: str = field(default_factory=utc_now)
    event_id: str = field(default_factory=lambda: new_id("evt"))
    seq: int | None = None


Listener = Callable[[RuntimeEvent], None]


class EventBus:
    """In-process event fan-out for the Qt layer and audit hooks.

    All runtime emits happen on the asyncio/Qt thread, but the bus tolerates
    emits from worker threads by hopping back to the captured loop.

    When a journal is attached, critical control events are synchronously
    persisted before any listener sees them. That closes the "EventBus already
    dispatched but SQLite not written yet" crash window.
    """

    def __init__(self, loop: asyncio.AbstractEventLoop | None = None):
        self._listeners: list[Listener] = []
        self._loop = loop
        self._lock = threading.RLock()
        self._journal: EventJournal | None = None
        self._trace_provider: Callable[[], str | None] | None = None

    def set_journal(self, journal: EventJournal | None) -> None:
        self._journal = journal

    def set_trace_provider(self, provider: "Callable[[], str | None] | None") -> None:
        """Correlate events with the transport trace without importing it here."""
        self._trace_provider = provider

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self, listener: Listener) -> None:
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def unsubscribe(self, listener: Listener) -> None:
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def emit(
        self,
        kind: str,
        session_id: str | None = None,
        /,
        **data: Any,
    ) -> None:
        # ``kind`` / ``session_id`` are positional-only so a payload may carry
        # its own ``kind`` or ``session_id`` without colliding with the envelope
        # parameters (the same class of bug already hit three times).
        # ``event_id`` is still accepted as a payload keyword for compatibility
        # and consumed as the envelope id rather than leaking into event.data.
        event_id = data.pop("event_id", None)
        event = RuntimeEvent(
            kind=kind, session_id=session_id, data=data,
            event_id=str(event_id) if event_id else new_id("evt"),
        )
        if self._trace_provider is not None and "trace_id" not in event.data:
            try:
                trace_id = self._trace_provider()
            except Exception:  # noqa: BLE001 - correlation must never break a turn
                trace_id = None
            if trace_id:
                event = replace(event, data={**event.data, "trace_id": trace_id})
                data = event.data
        critical = False
        if self._journal is not None:
            accepts = getattr(self._journal, "accepts", None)
            critical = bool(accepts(event.kind)) if callable(accepts) else False
            try:
                seq = self._journal.append(
                    event_id=event.event_id,
                    kind=event.kind,
                    session_id=event.session_id,
                    collaboration_id=str(data.get("collaboration_id") or "") or None,
                    turn_id=str(data.get("turn_id") or "") or None,
                    task_id=str(data.get("task_id") or "") or None,
                    status=str(data.get("status") or "") or None,
                    payload=data,
                )
                if seq is not None:
                    event = replace(event, seq=seq)
                elif critical:
                    import sys
                    print(
                        f"[EventBus] critical event {event.kind} was not journaled; "
                        "dispatch suppressed",
                        file=sys.stderr,
                    )
                    return
            except Exception as exc:  # noqa: BLE001
                import sys
                # A journal failure must never stop a running turn, but a
                # critical control event must not be dispatched before it is
                # durable. Suppress it and leave an explicit diagnostic.
                print(f"[EventBus] journal error: {type(exc).__name__}: {exc}", file=sys.stderr)
                if critical:
                    return
        loop = self._loop
        if loop is not None and loop.is_running() and threading.get_ident() != loop._thread_id:  # type: ignore[attr-defined]
            loop.call_soon_threadsafe(self._dispatch, event)
        else:
            self._dispatch(event)

    def _dispatch(self, event: RuntimeEvent) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener(event)
            except Exception as exc:  # noqa: BLE001
                # A broken UI listener must never take down a running turn.
                import sys
                print(f"[EventBus] listener error: {type(exc).__name__}: {exc}", file=sys.stderr)
