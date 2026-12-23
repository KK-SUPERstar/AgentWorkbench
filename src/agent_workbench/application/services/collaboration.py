"""Collaboration domain: collaborations, subscriptions, signals and recovery.

R2.2 batch 6. Subscriptions live here because they are the delivery surface of
a collaboration edge: an edge without a subscription delivers nothing, and a
subscription without an edge is rejected at creation.
"""

from __future__ import annotations

from typing import Any

from agent_workbench.application.service_base import ServiceBase
from agent_workbench.domain.entities import (
    Collaboration,
    ExternalEffect,
    SessionSubscription,
)
from agent_workbench.utils.ids import new_id


class CollaborationService(ServiceBase):
    """Owns collaboration lifecycle, subscription validation and delivery recovery."""

    domain = "collaboration"

    def create_subscription(
        self,
        *,
        subscriber_session_id: str,
        collaboration_id: str,
        source_session_ids: list[str] | None = None,
        event_kinds: list[str] | None = None,
        filters: dict[str, Any] | None = None,
        trigger_mode: str = "observe",
        wake_authorized: bool = False,
        cursor_seq: int | None = None,
        from_time: str | None = None,
        batch_window_ms: int = 1000,
        max_events_per_wake: int = 20,
        max_wakes_per_minute: int = 6,
        cooldown_s: int = 10,
        max_chain_depth: int = 8,
        max_inbox_pending: int = 500,
        priority: int = 0,
        expires_at: str | None = None,
    ) -> SessionSubscription:
        subscriber = self.repo.sessions.get(subscriber_session_id)
        if subscriber is None:
            raise KeyError("订阅会话不存在")
        if subscriber.archived:
            raise ValueError("归档会话不能创建订阅")
        collab = self.repo.collaborations.get(collaboration_id)
        if collab is None:
            raise KeyError("协作不存在")
        if collab.status not in ("running", "paused"):
            raise ValueError("只能订阅进行中或暂停的协作")
        members = set(self.repo.collaborations.members(collaboration_id))
        if subscriber_session_id not in members:
            raise ValueError("订阅会话不是该协作成员")
        if trigger_mode not in ("observe", "wake"):
            raise ValueError("trigger_mode 只能是 observe 或 wake")
        if trigger_mode == "wake" and not wake_authorized:
            raise ValueError("Wake 需要显式授权；请确认允许该订阅自动唤醒本会话")
        edges = self.repo.collab_edges.list(collaboration_id)
        sources = list(dict.fromkeys(source_session_ids or []))
        if not sources:
            sources = list(dict.fromkeys(
                edge.source_session_id for edge in edges
                if edge.target_session_id == subscriber_session_id
            ))
        if not sources:
            raise ValueError("该会话没有可订阅的入边来源")
        for source_id in sources:
            if source_id not in members or source_id == subscriber_session_id:
                raise ValueError("订阅来源必须是同一协作中的其他会话")
            if not any(
                edge.source_session_id == source_id and edge.target_session_id == subscriber_session_id
                for edge in edges
            ):
                raise ValueError(f"会话 {source_id} 没有指向订阅者的有向边")

        allowed_kinds = {
            "session_status", "turn_started", "turn_finished", "delivery",
            "collaboration", "tool_call", "tool_result", "task",
        }
        kinds = list(dict.fromkeys(event_kinds or []))
        unknown = [kind for kind in kinds if kind not in allowed_kinds]
        if unknown:
            raise ValueError(f"不支持订阅的事件类型：{', '.join(unknown)}")

        if cursor_seq is None:
            if from_time:
                cursor_seq = self.repo.events.seq_for_time(from_time)
            else:
                cursor_seq = self.repo.events.latest_seq()
        explicit_start = bool(from_time) or cursor_seq is not None and cursor_seq != self.repo.events.latest_seq()
        sub = SessionSubscription(
            id=new_id("sub"),
            subscriber_session_id=subscriber_session_id,
            collaboration_id=collaboration_id,
            source_session_ids=sources,
            event_kinds=kinds,
            filter=dict(filters or {}),
            trigger_mode=trigger_mode,
            cursor_seq=max(0, int(cursor_seq)),
            batch_window_ms=max(0, int(batch_window_ms)),
            max_events_per_wake=max(1, int(max_events_per_wake)),
            max_wakes_per_minute=max(1, int(max_wakes_per_minute)),
            cooldown_s=max(0, int(cooldown_s)),
            max_chain_depth=max(0, int(max_chain_depth)),
            max_inbox_pending=max(1, int(max_inbox_pending)),
            priority=int(priority),
            expires_at=expires_at,
        )
        self.repo.subscriptions.create(sub)
        if trigger_mode == "wake":
            self.repo.subscriptions.grant_wake(
                sub.id, granted_by="user", reason="会话订阅面板显式授权"
            )
        if explicit_start:
            self.runtime.subscriptions.backfill(sub.id)
        self.event_bus.emit(
            "subscription", subscriber_session_id,
            status="created", subscription_id=sub.id,
            collaboration_id=collaboration_id, trigger_mode=trigger_mode,
        )
        return sub

    def list_subscriptions(self, session_id: str | None = None) -> list[SessionSubscription]:
        return self.repo.subscriptions.list(subscriber_session_id=session_id)

    def set_subscription_enabled(self, subscription_id: str, enabled: bool) -> None:
        sub = self.repo.subscriptions.get(subscription_id)
        if sub is None:
            raise KeyError("订阅不存在")
        self.repo.subscriptions.set_enabled(subscription_id, enabled)
        self.event_bus.emit(
            "subscription", sub.subscriber_session_id,
            status="resumed" if enabled else "paused", subscription_id=subscription_id,
        )

    def delete_subscription(self, subscription_id: str) -> None:
        self.repo.subscriptions.delete(subscription_id)

    def subscription_status(self, session_id: str) -> dict[str, Any]:
        return self.runtime.subscriptions.status_for_session(session_id)

    def subscription_inbox(self, session_id: str, *, limit: int = 100):
        return self.repo.inbox.list_for_session(session_id, limit=limit)

    def active_collaborations(self, session_id: str) -> list[Collaboration]:
        return self.repo.collaborations.active_for_session_all(session_id)

    def peer_signals(
        self,
        session_id: str,
        target_session_id: str | None = None,
        *,
        collaboration_id: str | None = None,
    ) -> list[dict[str, Any]]:
        return self.runtime.peer_signals(
            session_id, target_session_id=target_session_id, collaboration_id=collaboration_id
        )

    def signals_for_session(
        self, session_id: str, collaboration_id: str | None = None
    ) -> list[dict[str, Any]]:
        return self.runtime.signals_for_session(
            session_id, collaboration_id=collaboration_id
        )

    # ---- collaboration --------------------------------------------------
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
    ) -> Collaboration:
        return await self.runtime.start_collaboration(
            initiator_session_id=initiator_session_id,
            partner_session_id=partner_session_id,
            mode=mode,
            direction=direction,
            initial_task=initial_task,
            max_deliveries=max_deliveries,
            stop_condition=stop_condition,
            member_session_ids=member_session_ids,
            edges=edges,
            budget=budget,
        )

    def pause_collaboration(self, collaboration_id: str) -> None:
        self.runtime.pause_collaboration(collaboration_id)

    async def resume_collaboration(self, collaboration_id: str) -> None:
        await self.runtime.resume_collaboration(collaboration_id)

    def stop_collaboration(self, collaboration_id: str, reason: str = "用户结束协作") -> None:
        self.runtime.stop_collaboration(collaboration_id, reason)

    async def finish_collaboration(self, collaboration_id: str, reason: str = "") -> dict[str, Any]:
        return await self.runtime.finish_collaboration(collaboration_id, reason)

    def list_collaborations(self, session_id: str | None = None) -> list[dict[str, Any]]:
        """列出协作，并附带各协作的意图信号（含 open，供拓扑面板展示）。

        返回 dict 而非 dataclass：``to_jsonable`` 对两者都支持，前端统一消费
        ``intent_signals``；scope='collab' 只取独立 relay 协作自己的信号。
        """
        import dataclasses

        rows: list[dict[str, Any]] = []
        for collab in self.repo.collaborations.list(session_id=session_id):
            item = dataclasses.asdict(collab)
            item["intent_signals"] = self.repo.groups.list_intent_signals(
                collab.id, limit=20, scope="collab",
            )
            open_signal = next(
                (s for s in item["intent_signals"] if s.get("status") == "open"), None,
            )
            item["open_intent_signal"] = open_signal
            rows.append(item)
        return rows

    # ---- 多 Agent 群组（委托 RuntimeManager 的 GroupOpsMixin） ------------
    async def create_group(
        self,
        *,
        name: str,
        objective: str,
        member_session_ids: list[str],
        roles: dict[str, str] | None = None,
        workspace_path: str | None = None,
        max_rounds: int = 0,
        retry_limit: int = 5,
        handoff: str = "message",
        budget: dict[str, Any] | None = None,
    ):
        return await self.runtime.create_group(
            name=name,
            objective=objective,
            member_session_ids=member_session_ids,
            roles=roles,
            workspace_path=workspace_path,
            max_rounds=max_rounds,
            retry_limit=retry_limit,
            handoff=handoff,
            budget=budget,
        )

    def list_groups(self, *, status: str | None = None):
        return self.runtime.list_groups(status=status)

    def group_detail(self, group_id: str):
        return self.runtime.group_detail(group_id)

    def set_group_routes(self, group_id: str, routes: list[dict[str, Any]]):
        return self.runtime.set_group_routes(group_id, routes)

    def group_messages(self, group_id: str, *, limit: int = 500):
        return self.runtime.group_messages(group_id, limit=limit)

    def update_group(self, group_id: str, **changes):
        return self.runtime.update_group(group_id, **changes)

    def archive_group(self, group_id: str, reason: str = "用户归档群组"):
        return self.runtime.archive_group(group_id, reason=reason)

    def delete_group(self, group_id: str):
        return self.runtime.delete_group(group_id)

    def add_member(self, group_id: str, session_id: str, role: str = "speaker", agent_id: str | None = None):
        return self.runtime.add_member(group_id, session_id, role, agent_id=agent_id)

    def remove_member(self, group_id: str, session_id: str):
        return self.runtime.remove_member(group_id, session_id)

    def reorder_members(self, group_id: str, ordered_session_ids: list[str]):
        return self.runtime.reorder_members(group_id, ordered_session_ids)

    def set_group_workspace(
        self, group_id: str, workspace_path: str | None,
        *, repo_root: str | None = None, repo_required: bool | None = None,
    ):
        return self.runtime.set_group_workspace(
            group_id, workspace_path, repo_root=repo_root, repo_required=repo_required,
        )

    def set_member_policy(self, group_id: str, session_id: str, **kwargs):
        return self.runtime.set_member_policy(group_id, session_id, **kwargs)

    def set_member_intents(self, group_id: str, intents: dict[str, str]):
        return self.runtime.set_member_intents(group_id, intents)

    async def send_group_message(self, group_id: str, sender_session_id: str, text: str,
                                 mention_session_ids: list[str] | None = None,
                                 client_message_id: str | None = None,
                                 mode: str = "safe"):
        return await self.runtime.send_group_message(
            group_id, sender_session_id, text, mention_session_ids, client_message_id, mode
        )

    async def start_group(self, group_id: str):
        return await self.runtime.start_group(group_id)

    def pause_group(self, group_id: str):
        return self.runtime.pause_group(group_id)

    async def resume_group(self, group_id: str):
        return await self.runtime.resume_group(group_id)

    def stop_group(self, group_id: str, reason: str = "用户停止群组"):
        return self.runtime.stop_group(group_id, reason)

    def uncertain_deliveries(self):
        return self.repo.recovery.list_uncertain()

    def recovery_actions(self, delivery_id: str):
        return self.repo.recovery.actions(delivery_id)

    def external_effects(self, delivery_id: str) -> list[ExternalEffect]:
        return self.repo.external_effects.list_by_delivery(delivery_id)

    async def resolve_uncertain_delivery(
        self,
        delivery_id: str,
        action: str,
        *,
        note: str | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        delivery, reason = self.repo.recovery.resolve(
            delivery_id, action, note=note, force=force,
        )
        if delivery is None:
            return {"status": "error", "error": reason}
        if action == "requeue":
            await self.runtime.bus.notify_pending(delivery.recipient_session_id)
        return {
            "status": "ok", "delivery_id": delivery.id,
            "delivery_status": delivery.status, "action": action,
        }
