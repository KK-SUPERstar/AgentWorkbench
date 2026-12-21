from __future__ import annotations

from typing import Any

from agent_workbench.domain.entities import Collaboration, Task
from agent_workbench.domain.enums import (
    CollaborationDirection,
    CollaborationMode,
    CollaborationStatus,
)
from agent_workbench.runtime.intent import (
    INTENT_PAUSING_SIGNALS,
    INTENT_SIGNAL_KINDS,
    SIGNAL_LABELS,
)
from agent_workbench.utils.ids import new_id


class CollaborationOpsMixin:
    """协作编排：启动、暂停、恢复、结束、成员消息与视角查询。

    拆出来是为了让 `RuntimeManager` 只保留会话调度主干；
    这些方法只依赖 manager 已备好的 `repo` / `bus` / `signals` /
    `event_bus` / `workers` / `deleting_sessions`，不持有额外状态。
    """

    async def start_collaboration(
        self,
        *,
        initiator_session_id: str,
        partner_session_id: str,
        mode: str,
        direction: str,
        initial_task: str,
        max_deliveries: int = 20,
        stop_condition: str | None = None,
        member_session_ids: list[str] | None = None,
        edges: list[tuple[str, str]] | None = None,
        budget: dict[str, Any] | None = None,
        enqueue_initial: bool = True,
    ) -> Collaboration:
        members = list(dict.fromkeys(member_session_ids or [initiator_session_id, partner_session_id]))
        if self.deleting_sessions.intersection(members):
            raise ValueError("协作成员正在删除")
        if initiator_session_id not in members:
            raise ValueError("发起会话必须在协作成员中")
        if partner_session_id not in members or partner_session_id == initiator_session_id:
            raise ValueError("配对会话必须是另一个协作成员")
        if len(members) < 2:
            raise ValueError("协作至少需要两个会话")
        if len(set(members)) != len(members):
            raise ValueError("协作成员不能重复")
        sessions = {}
        for session_id in members:
            session = self.repo.sessions.get(session_id)
            if session is None:
                raise KeyError(f"协作会话不存在：{session_id}")
            if session.archived:
                raise ValueError("归档会话不能参与协作")
            sessions[session_id] = session
            # A Session may participate in multiple independent collaborations.
            # Turns are still serialized by its single SessionWorker.
        if mode not in {m.value for m in CollaborationMode}:
            raise ValueError("未知协作模式")
        if direction not in {d.value for d in CollaborationDirection}:
            raise ValueError("未知协作方向")
        if direction == CollaborationDirection.ONE_WAY.value and len(members) > 2 and not edges:
            edges = [(members[i], members[i + 1]) for i in range(len(members) - 1)]
        if direction == CollaborationDirection.TWO_WAY.value and len(members) > 2 and not edges:
            raise ValueError("多会话双向协作必须显式提供通信边")

        collab = Collaboration(
            id=new_id("collab"),
            mode=mode,
            initiator_session_id=initiator_session_id,
            partner_session_id=partner_session_id,
            direction=direction,
            status=CollaborationStatus.RUNNING.value,
            max_deliveries=max(1, int(max_deliveries)),
            initial_task=initial_task,
            stop_condition=stop_condition,
        )
        task_budget = {"max_deliveries": max(1, int(max_deliveries))}
        task_budget.update(budget or {})
        task = Task(
            id=new_id("task"),
            title=(initial_task or "协作任务").strip()[:120] or "协作任务",
            goal=initial_task,
            status="running",
            owner_session_id=initiator_session_id,
            budget=task_budget,
            progress={"collaboration_id": collab.id, "delivery_count": 0},
            acceptance={"stop_condition": stop_condition} if stop_condition else {},
        )
        self.repo.tasks.create(task, members)
        collab.task_id = task.id
        self.repo.collaborations.create(collab)
        for session_id in members:
            role = "initiator" if session_id == initiator_session_id else (
                "partner" if session_id == partner_session_id else "member"
            )
            self.repo.collaborations.add_member(collab.id, session_id, role)
        if edges:
            for source, target in edges:
                if source not in sessions or target not in sessions:
                    raise ValueError("通信边的端点必须是协作成员")
                if source == target:
                    raise ValueError("通信边不能指向自己")
                self.repo.collab_edges.add(collab.id, source, target)
        elif len(members) == 2:
            self.repo.collab_edges.add(collab.id, initiator_session_id, partner_session_id)
            if direction == CollaborationDirection.TWO_WAY.value:
                self.repo.collab_edges.add(collab.id, partner_session_id, initiator_session_id)

        self.signals.open(collab)
        # 收消息模式（群组 handoff=message）：不自动派发初始目标——
        # 首棒成员等用户第一条消息才发言（用户是第一个发消息的）。
        if enqueue_initial:
            self.ensure_worker(initiator_session_id).enqueue_user(
                initial_task, collaboration_id=collab.id,
            )
        for session_id in members:
            self.ensure_worker(session_id)
            self.event_bus.emit("collaboration", session_id, status="started", collaboration=self._collab_dict(collab))
        return collab

    def pause_collaboration(self, collaboration_id: str) -> None:
        collab = self.repo.collaborations.get(collaboration_id)
        if collab is None:
            raise KeyError("协作不存在")
        self.repo.collaborations.update_status(collaboration_id, CollaborationStatus.PAUSED.value)
        self.signals.set_status(collaboration_id, CollaborationStatus.PAUSED.value)
        if collab.task_id:
            self.repo.tasks.set_status(collab.task_id, "paused")
        for session_id in self.repo.collaborations.members(collaboration_id):
            self.event_bus.emit("collaboration", session_id, status="paused", collaboration_id=collaboration_id)

    async def resume_collaboration(self, collaboration_id: str) -> None:
        collab = self.repo.collaborations.get(collaboration_id)
        if collab is None:
            raise KeyError("协作不存在")
        if collab.status != CollaborationStatus.PAUSED.value:
            return
        self.repo.collaborations.update_status(collaboration_id, CollaborationStatus.RUNNING.value)
        self.signals.set_status(collaboration_id, CollaborationStatus.RUNNING.value)
        if collab.task_id:
            self.repo.tasks.set_status(collab.task_id, "running")
        # 结构化意图（D-2）：人工 resume 视为已处理 open 的 blocked/need_info 信号。
        self._resolve_collaboration_intent_signals(collaboration_id, by="user")
        for session_id in self.repo.collaborations.members(collaboration_id):
            if self.repo.deliveries.pending_count(session_id):
                await self.bus.notify_pending(session_id)
            self.event_bus.emit("collaboration", session_id, status="resumed", collaboration_id=collaboration_id)

    def stop_collaboration(self, collaboration_id: str, reason: str = "用户结束协作") -> None:
        collab = self.repo.collaborations.get(collaboration_id)
        if collab is None:
            raise KeyError("协作不存在")
        self.repo.collaborations.update_status(collaboration_id, CollaborationStatus.ENDED.value, reason=reason)
        if collab.task_id:
            self.repo.tasks.set_status(collab.task_id, "cancelled", finished=True)
        self.repo.deliveries.cancel_for_collaboration(collaboration_id, reason)
        self.signals.close(collaboration_id)
        self._resolve_collaboration_intent_signals(collaboration_id, by="system")
        for session_id in self.repo.collaborations.members(collaboration_id):
            worker = self.workers.get(session_id)
            if worker and worker.current_turn_id:
                turn = self.repo.turns.get(worker.current_turn_id)
                if turn and turn.collaboration_id == collaboration_id:
                    worker.stop_current()
            self.event_bus.emit("collaboration", session_id, status="ended", collaboration_id=collaboration_id, reason=reason)

    async def finish_collaboration(self, collaboration_id: str, reason: str = "") -> dict[str, Any]:
        collab = self.repo.collaborations.get(collaboration_id)
        if collab is None:
            return {"status": "error", "error": "协作不存在"}
        if collab.status != CollaborationStatus.RUNNING.value:
            return {"status": "ok", "note": f"协作已处于 {collab.status} 状态"}
        self.repo.collaborations.update_status(
            collaboration_id, CollaborationStatus.ENDED.value, reason=reason or "模型结束协作"
        )
        if collab.task_id:
            self.repo.tasks.set_status(collab.task_id, "completed", finished=True)
        self.repo.deliveries.cancel_for_collaboration(collaboration_id, reason or "模型结束协作")
        self.signals.close(collaboration_id)
        self._resolve_collaboration_intent_signals(collaboration_id, by="system")
        for session_id in self.repo.collaborations.members(collaboration_id):
            self.event_bus.emit("collaboration", session_id, status="ended", collaboration_id=collaboration_id, reason=reason)
        return {"status": "ok", "collaboration_id": collaboration_id, "state": "ended"}

    # ---- 结构化意图信号（D-2：独立 relay 协作） ---------------------------
    def list_collaboration_intent_signals(
        self, collaboration_id: str, *, status: str | None = None, limit: int = 50,
    ) -> list[dict[str, Any]]:
        return self.repo.groups.list_intent_signals(
            collaboration_id, status=status, limit=limit, scope="collab",
        )

    def record_collaboration_intent_signal(
        self,
        collaboration_id: str,
        session_id: str,
        turn_id: str | None,
        kind: str,
        reason: str = "",
        details: Any = None,
    ) -> dict[str, Any]:
        """独立 relay 协作成员的显式意图上报（语义与群组一致）。

        - blocked / need_info：落库信号 + 暂停协作（暂停后不再自动投递下一棒），
          默认等人工 resume；resume 时统一 resolve 并恢复 pending 投递。
        - handoff：仅声明交接、记录信号与事件，不暂停。
        """
        if kind not in INTENT_SIGNAL_KINDS:
            return {"status": "error", "error": f"未知意图状态：{kind}"}
        collab = self.repo.collaborations.get(collaboration_id)
        if collab is None:
            return {"status": "error", "error": "协作不存在"}
        if collab.status != CollaborationStatus.RUNNING.value:
            return {"status": "denied", "error": f"协作状态为 {collab.status}，不能上报意图状态"}
        if session_id not in set(self.repo.collaborations.members(collaboration_id)):
            return {"status": "denied", "error": "当前会话不是该协作成员"}
        clean_reason = (reason or "").strip()[:1000]
        signal = self.repo.groups.add_intent_signal(
            group_id=collaboration_id, session_id=session_id, turn_id=turn_id,
            kind=kind, reason=clean_reason, details=details, scope="collab",
        )
        label = SIGNAL_LABELS.get(kind, kind)
        paused = False
        if kind in INTENT_PAUSING_SIGNALS and collab.status == CollaborationStatus.RUNNING.value:
            self.pause_collaboration(collaboration_id)
            paused = True
        self.event_bus.emit(
            "collaboration", None, status=f"intent_{kind}", collaboration_id=collaboration_id,
            member_session_id=session_id, signal_id=signal["id"], signal_kind=kind,
            reason=clean_reason, turn_id=turn_id, paused=paused,
        )
        return {
            "status": "ok", "signal_id": signal["id"], "kind": kind,
            "paused": paused, "label": label, "scope": "collab",
        }

    def _resolve_collaboration_intent_signals(
        self, collaboration_id: str, *, by: str = "user",
    ) -> int:
        try:
            resolved = self.repo.groups.resolve_intent_signals(
                collaboration_id, resolved_by=by, scope="collab",
            )
        except Exception:  # noqa: BLE001
            return 0
        if resolved:
            self.event_bus.emit(
                "collaboration", None, status="intent_signals_resolved",
                collaboration_id=collaboration_id, count=resolved, resolved_by=by,
            )
        return resolved

    async def send_from_collaboration(
        self,
        collaboration_id: str,
        sender_session_id: str,
        target_session_id: str,
        content: str,
        source_turn_id: str | None,
    ) -> dict[str, Any]:
        if self.deleting_sessions.intersection((sender_session_id, target_session_id)):
            return {"status": "denied", "error": "会话正在删除"}
        collab = self.repo.collaborations.get(collaboration_id)
        if collab is None:
            return {"status": "denied", "error": "协作不存在"}
        if collab.status != CollaborationStatus.RUNNING.value:
            return {"status": "denied", "error": f"协作状态为 {collab.status}，不能发送"}
        members = set(self.repo.collaborations.members(collaboration_id))
        if sender_session_id not in members or target_session_id not in members:
            return {"status": "denied", "error": "目标会话不在本次协作授权范围内"}
        if sender_session_id == target_session_id:
            return {"status": "denied", "error": "不能向自己发送消息"}
        allowed_targets = set(self.repo.collab_edges.targets(collaboration_id, sender_session_id))
        if allowed_targets and target_session_id not in allowed_targets:
            return {"status": "denied", "error": "该目标不在当前会话的出边授权范围内"}
        source_turn = self.repo.turns.get(source_turn_id) if source_turn_id else None
        delivery, reason = await self.bus.enqueue(
            collaboration_id=collaboration_id,
            sender_session_id=sender_session_id,
            recipient_session_id=target_session_id,
            body=content,
            source_turn_id=source_turn_id,
            causation_id=source_turn_id,
            task_id=collab.task_id,
            chain_depth=(source_turn.chain_depth + 1) if source_turn else 1,
            trace_id=(source_turn.trace_id or source_turn_id) if source_turn else source_turn_id,
            correlation_id=(
                source_turn.correlation_id or source_turn.trace_id or source_turn_id
                if source_turn else source_turn_id
            ),
        )
        if delivery is None:
            if reason == "达到最大投递轮数":
                self.signals.close(collaboration_id)
            return {"status": "denied" if "状态" in reason or "授权" in reason else "error", "error": reason}
        return {"status": "queued", "delivery_id": delivery.id}

    def active_collaborations(self, session_id: str) -> list[Collaboration]:
        return self.repo.collaborations.active_for_session_all(session_id)

    def peer_signals(
        self,
        session_id: str,
        target_session_id: str | None = None,
        *,
        collaboration_id: str | None = None,
    ) -> list[dict[str, Any]]:
        return self.signals.snapshot(
            session_id,
            target_session_id=target_session_id,
            collaboration_id=collaboration_id,
        )

    def signals_for_session(
        self, session_id: str, collaboration_id: str | None = None
    ) -> list[dict[str, Any]]:
        return self.signals.signals_for_session(session_id, collaboration_id=collaboration_id)

    def _collab_dict(self, collab: Collaboration) -> dict[str, Any]:
        return {
            "id": collab.id,
            "mode": collab.mode,
            "initiator_session_id": collab.initiator_session_id,
            "partner_session_id": collab.partner_session_id,
            "direction": collab.direction,
            "status": collab.status,
            "max_deliveries": collab.max_deliveries,
            "delivery_count": collab.delivery_count,
            "member_ids": self.repo.collaborations.members(collab.id),
            "edges": [
                [edge.source_session_id, edge.target_session_id]
                for edge in self.repo.collab_edges.list(collab.id)
            ],
        }
