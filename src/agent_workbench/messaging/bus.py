from __future__ import annotations

import asyncio
from typing import Awaitable, Callable

from agent_workbench.domain.entities import Delivery
from agent_workbench.runtime.events import EventBus
from agent_workbench.storage.repositories import Repository
from agent_workbench.utils.ids import new_id

WakeCallback = Callable[[str], Awaitable[None] | None]


class DurableMessageBus:
    """SQLite-backed delivery log plus an asyncio wake-up signal.

    The database is the source of truth; the wake callback only shortens latency.
    No model calls and no content rewriting happen here.
    """

    def __init__(self, repo: Repository, event_bus: EventBus, wake: WakeCallback | None = None):
        self.repo = repo
        self.event_bus = event_bus
        self.wake = wake

    def set_wake(self, wake: WakeCallback) -> None:
        self.wake = wake

    async def enqueue(
        self,
        *,
        collaboration_id: str,
        sender_session_id: str,
        recipient_session_id: str,
        body: str,
        source_turn_id: str | None = None,
        causation_id: str | None = None,
        task_id: str | None = None,
        chain_depth: int = 0,
        trace_id: str | None = None,
        correlation_id: str | None = None,
        message_id: str | None = None,
    ) -> tuple[Delivery | None, str]:
        delivery, reason = self.repo.deliveries.enqueue_checked(
            delivery_id=new_id("dlv"),
            collaboration_id=collaboration_id,
            sender_session_id=sender_session_id,
            recipient_session_id=recipient_session_id,
            source_turn_id=source_turn_id,
            causation_id=causation_id,
            body=body,
            task_id=task_id,
            chain_depth=chain_depth,
            trace_id=trace_id,
            correlation_id=correlation_id,
            message_id=message_id,
        )
        if delivery is None:
            self.event_bus.emit(
                "delivery", recipient_session_id,
                status="ignored", reason=reason, collaboration_id=collaboration_id,
            )
            return None, reason
        self.event_bus.emit(
            "delivery", recipient_session_id,
            status="queued", delivery_id=delivery.id,
            collaboration_id=collaboration_id, sender_session_id=sender_session_id,
            source_session_id=sender_session_id,
            chain_depth=delivery.chain_depth, trace_id=delivery.trace_id,
            correlation_id=delivery.correlation_id,
            body_preview=body[:160],
        )
        await self._notify(recipient_session_id)
        return delivery, "queued"

    async def _notify(self, session_id: str) -> None:
        if self.wake is None:
            return
        result = self.wake(session_id)
        if asyncio.iscoroutine(result):
            await result

    async def notify_pending(self, session_id: str) -> None:
        if self.repo.deliveries.pending_count(session_id) > 0:
            await self._notify(session_id)

    def claim_next(self, recipient_session_id: str) -> Delivery | None:
        return self.repo.deliveries.claim_next(recipient_session_id)

    def mark_running(self, delivery_id: str) -> None:
        self.repo.deliveries.mark_running(delivery_id)

    def mark_completed(
        self, delivery_id: str, *, expected_attempt: int | None = None
    ) -> bool:
        changed = self.repo.deliveries.mark_completed(
            delivery_id, expected_attempt=expected_attempt
        )
        if changed:
            self.event_bus.emit("delivery", None, status="completed", delivery_id=delivery_id)
        return changed

    def mark_failed(
        self,
        delivery_id: str,
        error: str,
        *,
        expected_attempt: int | None = None,
    ) -> bool:
        changed = self.repo.deliveries.mark_failed(
            delivery_id, error, expected_attempt=expected_attempt
        )
        if changed:
            self.event_bus.emit(
                "delivery", None, status="failed", delivery_id=delivery_id, error=error
            )
        return changed

    def mark_uncertain(
        self,
        delivery_id: str,
        error: str,
        *,
        expected_attempt: int | None = None,
    ) -> bool:
        changed = self.repo.deliveries.mark_uncertain(
            delivery_id, error, expected_attempt=expected_attempt
        )
        if changed:
            self.event_bus.emit(
                "delivery", None, status="uncertain", delivery_id=delivery_id, error=error
            )
        return changed

    def requeue(
        self,
        delivery_id: str,
        note: str | None = None,
        *,
        expected_attempt: int | None = None,
    ) -> bool:
        changed = self.repo.deliveries.requeue(
            delivery_id, note, expected_attempt=expected_attempt
        )
        if changed:
            self.event_bus.emit("delivery", None, status="requeued", delivery_id=delivery_id, note=note)
        return changed

    def pending_count(self, session_id: str) -> int:
        return self.repo.deliveries.pending_count(session_id)

    def recover_startup(self) -> int:
        count = self.repo.deliveries.recover_startup()
        if count:
            self.event_bus.emit("delivery", None, status="recovered_uncertain", count=count)
        return count
