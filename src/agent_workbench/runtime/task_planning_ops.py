"""Runtime side effects for TaskPlanningService: stage deliveries, escalation
pause and task.completed -> group finalization.

Kept in a mixin so RuntimeManager stays within the R2 size target while the
planning service itself remains a plain service (no agent loop).
"""

from __future__ import annotations

from typing import Any

from agent_workbench.domain.entities import Collaboration, utc_now
from agent_workbench.domain.enums import CollaborationDirection, CollaborationMode
from agent_workbench.runtime.task_planning import TaskPlanningService
from agent_workbench.utils.ids import new_id


class TaskPlanningOpsMixin:
    def _init_task_planning(self) -> None:
        self.planning = TaskPlanningService(
            self.repo,
            event_bus=self.event_bus,
            delivery_sink=self._deliver_stage_ask,
            escalation_sink=self._on_stage_escalated,
            task_complete_sink=self._on_stage_task_completed,
        )
        from agent_workbench.runtime.push_gate import PushGateService

        self.push_gate = PushGateService(
            self.repo, planning=self.planning, event_bus=self.event_bus,
        )
        self.planning.push_gate = self.push_gate

    def _stage_plan_active_for_group(self, group_id: str) -> bool:
        if not hasattr(self, "planning"):
            return False
        group = self.repo.groups.get(group_id)
        if group is None or not group.task_id:
            return False
        try:
            return bool(self.repo.planning.has_stage_plan(group.task_id))
        except Exception:  # noqa: BLE001 - legacy path must survive pre-migration DBs
            return False

    def _stage_collaboration_for_task(self, task_id: str, recipient: str) -> str | None:
        """Reuse the task's running collaboration or create a stage-only relay."""
        for collab in self.repo.collaborations.by_task(task_id):
            if collab.status == "running":
                return collab.id
        task = self.repo.tasks.get(task_id)
        if task is None:
            return None
        sessions = self.repo.tasks.sessions(task_id)
        if task.owner_session_id and task.owner_session_id not in sessions:
            sessions.insert(0, task.owner_session_id)
        candidates = [s for s in sessions if self.repo.sessions.get(s) is not None]
        if recipient and recipient not in candidates and self.repo.sessions.get(recipient) is not None:
            candidates.append(recipient)
        if not candidates or recipient not in candidates:
            return None
        initiator = candidates[0]
        partner = recipient if recipient != initiator else (candidates[1] if len(candidates) > 1 else initiator)
        collab = Collaboration(
            id=new_id("col"), mode=CollaborationMode.RELAY.value,
            initiator_session_id=initiator, partner_session_id=partner,
            direction=CollaborationDirection.ONE_WAY.value, status="running",
            max_deliveries=500, initial_task=task.title or task.goal or task_id,
            task_id=task_id, created_at=utc_now(), updated_at=utc_now(),
        )
        self.repo.collaborations.create(collab)
        for member in dict.fromkeys(candidates):
            self.repo.collaborations.add_member(collab.id, member, "member")
        return collab.id

    async def _deliver_stage_ask(self, action: dict[str, Any]) -> None:
        meta = action.get("metadata") or {}
        task_id = str(meta.get("task_id") or "")
        recipient = str(action.get("recipient_session_id") or "")
        if not task_id or not recipient:
            return
        if self.repo.sessions.get(recipient) is None:
            self.event_bus.emit(
                "delivery", recipient, status="ignored", reason="阶段投递目标会话不存在",
                task_id=task_id, stage_id=meta.get("stage_id"),
            )
            return
        collaboration_id = self._stage_collaboration_for_task(task_id, recipient)
        if not collaboration_id:
            self.event_bus.emit(
                "delivery", recipient, status="ignored", reason="无法建立阶段投递协作",
                task_id=task_id, stage_id=meta.get("stage_id"),
            )
            return
        task = self.repo.tasks.get(task_id)
        sender = (task.owner_session_id if task is not None else None) or "system"
        idempotency_key = action.get("idempotency_key") or meta.get("idempotency_key")
        await self.bus.enqueue(
            collaboration_id=collaboration_id,
            sender_session_id=sender,
            recipient_session_id=recipient,
            body=str(action.get("body") or ""),
            task_id=task_id,
            correlation_id=None,
            causation_id=str(idempotency_key) if idempotency_key else None,
            source_turn_id=None,
        )

    async def _on_stage_escalated(self, esc: dict[str, Any]) -> None:
        group_id = esc.get("group_id")
        if not group_id:
            return
        group = self.repo.groups.get(group_id)
        if group is None or group.status != "active":
            return
        try:
            self.pause_group(group_id)
        except Exception:  # noqa: BLE001 - escalation signal/event already recorded
            pass
        self.event_bus.emit(
            "group", None, status="stage_escalated", group_id=group_id,
            task_id=esc.get("task_id"), stage_id=esc.get("stage_id"),
            reason=esc.get("reason"),
        )

    async def _on_stage_task_completed(self, done: dict[str, Any]) -> None:
        task_id = done.get("task_id")
        if not task_id:
            return
        group_id = self.repo.planning.group_id_for_task(task_id)
        if not group_id:
            return
        group = self.repo.groups.get(group_id)
        if group is None or group.status != "active":
            return
        group.verdict = "accepted"
        group.verdict_reason = "阶段评审全部通过（事件级同步）"
        self.repo.groups.update(group)
        self._finish_accepted(group)