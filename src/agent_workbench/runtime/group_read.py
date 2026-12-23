"""群组读模型（A11 职责提取）。

只做查询与投影：群组详情、进度、共享时间线、旧数据回填。
不写业务状态、不派发执行，因此可以被 API 层直接复用而不经过运行时写路径。
"""

from __future__ import annotations

from typing import Any

from agent_workbench.domain.entities import AgentGroup
from agent_workbench.messaging.conversations import ConversationMessage
from agent_workbench.providers.specs import model_supports_thinking


class GroupReadMixin:
    """群组查询与投影（只读）。"""

    # ---- 查询 ------------------------------------------------------------
    def _group_for_collaboration(self, collaboration_id: str | None) -> AgentGroup | None:
        """按协作反查群组。

        只缓存 ``collaboration_id -> group_id`` 的映射，群组对象每次都从仓储重读：
        验收结论、轮次、状态都写在同一行上，缓存对象会让接力读到过期快照
        （末位已提交 accepted 却仍然继续派活）。
        """
        if not collaboration_id:
            return None
        ids = getattr(self, "_group_id_by_collab", None)
        if ids is None or collaboration_id not in ids:
            ids = {
                group.collaboration_id: group.id
                for group in self.repo.groups.list()
                if group.collaboration_id
            }
            self._group_id_by_collab = ids
        group_id = ids.get(collaboration_id)
        if group_id is None:
            return None
        group = self.repo.groups.get(group_id)
        if group is None:
            # 群组已删除：同步清掉失效映射，避免之后一直走 miss 分支。
            self._group_id_by_collab = {
                key: value for key, value in ids.items() if value != group_id
            }
        return group

    def _group_for_member_session(self, session_id: str | None) -> AgentGroup | None:
        """按成员会话反查群组（无载体协作的群组在收尾时靠它定位）。"""
        if not session_id:
            return None
        for group in self.repo.groups.list():
            if session_id in self.repo.groups.member_session_ids(group.id):
                return self.repo.groups.get(group.id)
        return None

    def list_groups(self, *, status: str | None = None) -> list[AgentGroup]:
        return self.repo.groups.list(status=status)

    def get_group(self, group_id: str) -> AgentGroup | None:
        return self.repo.groups.get(group_id)

    def group_detail(self, group_id: str) -> dict[str, Any] | None:
        group = self.repo.groups.get(group_id)
        if group is None:
            return None
        member_intents = self.repo.groups.member_intents(group_id)
        members = []
        for member in self.repo.groups.members(group_id):
            session = self.repo.sessions.get(member.session_id)
            model_config = None
            models = getattr(self.repo, "models", None)
            if session is not None and models is not None:
                model_config = models.get(getattr(session, "model_config_id", "") or "")
            agent = self.repo.agents.get(member.agent_id or "") if member.agent_id else None
            members.append({
                "session_id": member.session_id,
                "agent_id": member.agent_id,
                "context_kind": session.context_kind if session else None,
                "role": member.role,
                "speak_order": member.speak_order,
                "name": session.name if session else "（会话已删除）",
                "status": session.status if session else "deleted",
                "connection_state": session.connection_state if session else "offline",
                "model_config_id": (
                    (getattr(session, "model_config_id", "") or None) if session else None
                ),
                "model_display_name": session.model_display_name if session else "",
                # 三值：True=明确支持，False=明确不支持/未标记，None=成员尚未绑定可用模型。
                "model_supports_thinking": model_supports_thinking(model_config),
                "workspace_path": session.workspace_path if session else None,
                # 人工定义的成员分工 + 群组范围内可用的工具执行能力。
                "member_intent": member_intents.get(member.session_id, ""),
                "tool_policy": self.repo.groups.get_member_policy(group_id, member.session_id),
                "execution_mode": agent.execution_mode if agent else "agent",
                "reviewer_slot": agent.reviewer_slot if agent else "",
            })
        group_sessions = [
            {
                "id": gs.id, "group_id": gs.group_id, "title": gs.title,
                "objective": gs.objective, "workspace_path": gs.workspace_path,
                "status": gs.status, "round_no": gs.round_no,
                "max_rounds": gs.max_rounds, "created_at": gs.created_at,
            }
            for gs in self.repo.groups.list_group_sessions(group_id)
        ]
        progress = self.group_progress(group_id)
        return {
            **group.snapshot(),
            "members": members,
            "group_sessions": group_sessions,
            "routes": self.repo.groups.routes(group_id),
            "progress": progress,
            # 结构化意图：open 的成员意图信号（blocked / need_info / handoff）。
            "intent_signals": self.repo.groups.list_intent_signals(group_id, limit=20),
            # D-1：本轮各成员完成判据自报（末位验收聚合的依据）。
            "done_criteria_reports": self.repo.groups.latest_done_criteria_reports(
                group_id, round_no=int(group.round_no or 0),
            ),
            "review_rounds": self.repo.group_reviews.list_rounds(group_id),
        }

    def group_progress(self, group_id: str) -> dict[str, Any]:
        group = self.repo.groups.get(group_id)
        if group is None:
            return {"status": "error", "error": "群组不存在"}
        collab = self.repo.collaborations.get(group.collaboration_id) if group.collaboration_id else None
        delivery_count = collab.delivery_count if collab else 0
        turns = 0
        if collab is not None:
            rows = self.repo.db.query(
                "SELECT COUNT(*) AS n FROM turns WHERE collaboration_id=?", (collab.id,)
            )
            turns = int(rows[0]["n"]) if rows else 0
        current_speaker = None
        next_speaker = None
        if collab is not None:
            active = self.repo.db.query(
                """
                SELECT session_id FROM turns
                WHERE collaboration_id=? AND status='running'
                ORDER BY started_at DESC, created_at DESC
                LIMIT 1
                """,
                (collab.id,),
            )
            if active:
                current_speaker = str(active[0]["session_id"])

            if group.status == "active" and group.auto_relay:
                relay_from = current_speaker or self._last_completed_speaker(collab.id)
                if self.repo.groups.routes(group_id):
                    route = self.repo.groups.route_for_source(group_id, relay_from or "")
                    next_speaker = route["target_session_id"] if route else None
                else:
                    next_speaker = self._next_speaker(group_id, relay_from)
        budget = None
        if group.task_id:
            task = self.repo.tasks.get(group.task_id)
            if task is not None:
                budget = {
                    "status": task.status,
                    "budget": dict(task.budget),
                    "budget_blocked": bool(task.progress.get("budget_blocked")),
                    "recovery_required": bool(task.progress.get("recovery_required")),
                }
        return {
            "group_id": group_id,
            "status": group.status,
            "collaboration_status": collab.status if collab else None,
            "delivery_count": delivery_count,
            "turn_count": turns,
            "max_rounds": group.max_rounds,
            "round_no": int(getattr(group, "round_no", 0) or 0),
            "verdict": getattr(group, "verdict", None),
            "verdict_reason": getattr(group, "verdict_reason", None),
            "pending_interjections": len(self.repo.groups.pending_interjections(group_id)),
            "auto_relay": bool(group.auto_relay),
            "current_speaker": current_speaker,
            "next_speaker": next_speaker,
            "ended_reason": group.ended_reason,
            "budget": budget,
        }

    def group_messages(self, group_id: str, *, limit: int = 500) -> list[dict[str, Any]]:
        """群组共享时间线：优先读统一消息表；无记录时回退旧的成员会话聚合。

        统一表是群组消息的事实来源，不依赖成员 Session 的生命周期；回退分支只用于
        Migration 14 之前创建的历史群组，避免升级后旧群组突然“清空”。
        """
        group = self.repo.groups.get(group_id)
        if group is None:
            return []
        conversation_id = self._conversations.ensure_conversation(
            "group", group_id, title=group.name
        )
        self._backfill_if_needed(group)
        items = self._conversations.latest(conversation_id, limit=max(1, min(5000, int(limit))))
        return [self._legacy_message_row(item) for item in items]

    def _backfill_if_needed(self, group: AgentGroup, *, exclude_turn_id: str | None = None) -> None:
        """旧群组（Migration 14 前）懒迁移：把成员会话聚合出的历史一次性搬进统一表。

        只在新表为空时执行；``exclude_turn_id`` 用于接力写入前排除当前轮次，
        避免当前输出既被回填又被 append 一次。
        """
        conversation_id = self._conversations.ensure_conversation(
            "group", group.id, title=group.name
        )
        if self._conversations.count(conversation_id) > 0:
            return
        migrated = getattr(self, "_backfilled_groups", None)
        if migrated is None:
            migrated = set()
            self._backfilled_groups = migrated
        if group.id in migrated:
            return
        legacy = self._aggregate_legacy_messages(group, limit=5000)
        for row in legacy:
            if exclude_turn_id and row.get("turn_id") == exclude_turn_id:
                continue
            if not str(row.get("content") or "").strip():
                # 空内容轮次（未产出输出的 user 轮/失败轮）不进群组时间线，
                # 否则界面渲染空气泡——看起来"消息闪一下就没了"。
                continue
            sender_type = "user" if row["role"] == "user" else "agent"
            self._conversations.append(
                conversation_id,
                sender_id=row.get("session_id") or "user",
                sender_type=sender_type,
                content=row["content"],
                source_session_id=row.get("session_id"),
                source_turn_id=row.get("turn_id"),
                status="completed",
                metadata={"backfilled": True},
                created_at=row.get("created_at"),
            )
        migrated.add(group.id)

    def _aggregate_legacy_messages(self, group: AgentGroup, *, limit: int) -> list[dict[str, Any]]:
        """Migration 14 之前的群组：聚合成员会话里属于该协作的轮次消息（只读回退）。"""
        if not group.collaboration_id:
            return []
        session_ids = self.repo.groups.member_session_ids(group.id)
        rows: list[dict[str, Any]] = []
        for session_id in session_ids:
            session = self.repo.sessions.get(session_id)
            sender_name = session.name if session else "未知会话"
            messages = self.repo.messages.list(session_id, limit=limit)
            for message in messages:
                turn = self.repo.turns.get(message.turn_id) if message.turn_id else None
                if turn is None or turn.collaboration_id != group.collaboration_id:
                    continue
                if message.kind == "collaboration":
                    sender = (message.metadata or {}).get("from_session_name") or sender_name
                    role = "agent"
                elif message.role == "user":
                    sender = "用户"
                    role = "user"
                elif message.role == "system":
                    continue
                else:
                    sender = sender_name
                    role = "agent"
                rows.append({
                    "id": message.id,
                    "session_id": session_id,
                    "sender": sender,
                    "role": role,
                    "kind": message.kind,
                    "content": message.content,
                    "turn_id": message.turn_id,
                    "created_at": message.created_at,
                })
        rows.sort(key=lambda item: item["created_at"])
        return rows[-limit:]

    def _legacy_message_row(self, message: ConversationMessage) -> dict[str, Any]:
        """把统一 Message 映射成旧接口形态，前端零改动即可读到新数据。"""
        if message.sender_type == "user":
            sender = "用户"
            role = "user"
            session_id = message.source_session_id
        elif message.sender_type == "system":
            sender = "系统"
            role = "agent"
            session_id = None
        else:
            session = self.repo.sessions.get(message.sender_id)
            sender = session.name if session else message.sender_id
            role = "agent"
            session_id = message.source_session_id or message.sender_id
        return {
            "id": message.id,
            "message_id": message.id,
            "conversation_id": message.conversation_id,
            "sequence": message.sequence,
            "session_id": session_id,
            "sender": sender,
            "role": role,
            # 前端靠 kind 区分正文（group）/ 轮次分隔（round）/ 验收结论（verdict），
            # role 保持旧值不变，避免老页面按 role 分支时误判。
            "kind": (message.metadata or {}).get("kind") or "group",
            "content": message.content,
            "turn_id": message.source_turn_id,
            "created_at": message.created_at,
            "status": message.status,
            "round_no": (message.metadata or {}).get("round"),
            # 结构化意图：intent_ask（本轮结构化要求）/ intent 信号元数据
            # （signal_id / signal_kind / session_id / reason）供前端渲染。
            "metadata": message.metadata or {},
        }
