"""A08：事务事件箱（outbox）的提交后分发。

从 ``RuntimeManager`` 拆出，避免继续推高 manager 行数（A11 的同一方向）：
manager 只保留会话调度主干，事件箱分发是可独立测试的普通组件。
"""

from __future__ import annotations

from typing import Any


class OutboxMixin:
    """把已提交的事务事件可靠地分发给订阅者。

    事件在业务事务内落库（见 ``storage.repositories.OutboxRepository``），
    这里只负责"提交后分发"：认领（pending→publishing）后逐个 emit，
    成功再标记 published。进程在认领与发布之间崩溃时，启动阶段的
    ``requeue_publishing()`` 会把它们退回 pending 重发。
    """

    def drain_outbox(self, limit: int = 100) -> int:
        rows = self.repo.outbox.claim_batch(limit)
        published: list[str] = []
        for row in rows:
            payload: dict[str, Any] = dict(row.get("payload") or {})
            # 动态 kind 是事件箱的设计：事件类型由落库时的业务决定。
            emit_payload: dict[str, Any] = dict(payload)
            if row.get("task_id") is not None:
                emit_payload["task_id"] = row.get("task_id")
            if row.get("turn_id") is not None:
                emit_payload["turn_id"] = row.get("turn_id")
            if row.get("collaboration_id") is not None:
                emit_payload["collaboration_id"] = row.get("collaboration_id")
            if row.get("group_id") is not None:
                emit_payload["group_id"] = row.get("group_id")
            # event_id is consumed as the envelope id; dict merge avoids the
            # duplicate-keyword collision if a stored payload also carries one.
            emit_payload["event_id"] = row["event_id"]
            self.event_bus.emit(
                row["kind"], row.get("session_id"), **emit_payload,
            )
            published.append(row["id"])
        self.repo.outbox.mark_published(published)
        return len(published)