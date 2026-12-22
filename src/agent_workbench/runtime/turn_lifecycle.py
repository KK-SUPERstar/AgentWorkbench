"""轮次生命周期（TurnLifecycle）。

R2.4 目的：把 ``SessionWorker`` 里所有 ``turns.status`` / ``sessions.status``
写入收敛到一个类，使 Turn 的状态只有一条写入路径。

严格约束（R2.4 不允许改行为）：

* 只搬运**完全相同的语句与顺序**，不新增判断、不改错误文本、不改事件字段；
* 决策仍在调用方（是否 interrupted、是否预算暂停、是否 uncertain）；
* ``TurnFinalizer`` 一行不改逻辑，只把它的 host 从 worker 换成 lifecycle，
  于是"轮次落终态"也走同一入口；
* 状态字段（``_current_turn_id`` / ``_partial_text`` 等）仍留在 worker 上，
  本类通过 ``host`` 读写，避免 R2.4 同时搬状态容器。

``ExecutionPipeline``（R2.5）不得直接写状态，需要改状态时调用本类方法。
"""

from __future__ import annotations

import asyncio
import dataclasses
from typing import Any

from agent_workbench.domain.entities import Session, Turn
from agent_workbench.domain.enums import MessageKind, MessageRole, SessionStatus, TurnStatus
from agent_workbench.messaging.conversations import ConversationStore
from agent_workbench.providers.errors import build_catalog_error, classify, is_cancellation
from agent_workbench.providers.retry import RequestInterrupted, RetryExhausted
from agent_workbench.runtime.execution_identity import clear_execution_identity
from agent_workbench.runtime.side_effects import SideEffectManager
from agent_workbench.runtime.turn_errors import GuardBlockedError
from agent_workbench.runtime.turn_finalizer import TurnFinalizer
from agent_workbench.utils.ids import new_id


class TurnLifecycle:
    """Single writer for Turn / Session status.

    ``host`` is the owning :class:`SessionWorker`. Only attributes that already
    existed there are touched; nothing new is stored on the worker.
    """

    def __init__(self, host: Any):
        self.host = host

    # ---- host shims (TurnFinalizer 需要这些名字) -------------------------
    @property
    def repo(self):
        return self.host.repo

    @property
    def event_bus(self):
        return self.host.event_bus

    @property
    def bus(self):
        return self.host.bus

    @property
    def session_id(self) -> str:
        return self.host.session_id

    @property
    def finalizer(self) -> TurnFinalizer:
        finalizer = getattr(self, "_turn_finalizer", None)
        if finalizer is None:
            finalizer = TurnFinalizer(self)
            self._turn_finalizer = finalizer
        return finalizer

    @property
    def conversations(self) -> ConversationStore:
        store = getattr(self, "_conversation_store", None)
        if store is None:
            store = ConversationStore(self.repo.db)
            self._conversation_store = store
        return store

    def message_payload(self, turn: Turn, status: str, **extra: Any) -> dict[str, Any] | None:
        """把 Turn 的推进写回统一消息，返回可广播的帧字段。

        只有由投递触发的 Turn（``source_delivery_id`` 非空）才对应一条消息；
        普通用户提问没有 message_id，返回 None，调用方不发半条帧。
        事件名必须由调用方字面量给出，这里不做动态 emit。
        """
        delivery_id = getattr(turn, "source_delivery_id", None)
        if not delivery_id:
            return None
        delivery = self.repo.deliveries.get(delivery_id)
        message_id = getattr(delivery, "message_id", None) if delivery is not None else None
        if not message_id:
            return None
        message = self.conversations.get(message_id)
        self.conversations.update_status(message_id, status)
        return {
            "turn_id": turn.id,
            "delivery_id": delivery_id,
            "message_id": message_id,
            "conversation_id": message.conversation_id if message is not None else None,
            # 前端按事件重建消息对象，缺 sequence 会把已有序号覆盖成 0。
            "sequence": message.sequence if message is not None else None,
            "status": status,
            **extra,
        }

    # ---- 1. 会话状态 -----------------------------------------------------
    def set_status(self, status: str) -> None:
        self.repo.sessions.set_status(self.session_id, status)
        request = getattr(self.host, "_current_request", None)
        collaboration_id = getattr(request, "collaboration_id", None) if request else None
        self.event_bus.emit(
            "session_status", self.session_id, status=status,
            collaboration_id=collaboration_id,
        )

    def set_connection(self, state: str) -> None:
        self.repo.sessions.set_connection_state(self.session_id, state)
        self.event_bus.emit("session_connection", self.session_id, state=state)

    def refresh_queued_status(self) -> None:
        session = self.repo.sessions.get(self.session_id)
        if session and session.status in (SessionStatus.IDLE.value, SessionStatus.PAUSED.value):
            self.set_status(SessionStatus.QUEUED.value)

    # ---- 2. 轮次创建（唯一入口） -----------------------------------------
    def create_turn(self, request: Any, session: Session, task_id: str | None) -> Turn:
        host = self.host
        turn_id = new_id("turn")
        trace_id = request.trace_id or new_id("trace")
        correlation_id = request.correlation_id or trace_id
        turn_kwargs = dict(
            turn_id=turn_id,
            session_id=self.session_id,
            trigger=request.trigger,
            collaboration_id=request.collaboration_id,
            source_delivery_id=request.delivery_id,
            task_id=task_id,
            subscription_id=request.subscription_id,
            inbox_event_id=request.inbox_event_ids[0] if request.inbox_event_ids else None,
            chain_depth=request.chain_depth,
            trace_id=trace_id,
            correlation_id=correlation_id,
            causation_id=request.causation_id,
            root_turn_id=request.root_turn_id or turn_id,
            status=TurnStatus.RUNNING.value,
        )
        if request.inbox_event_ids:
            # The Turn and the consumed inbox rows are one durable boundary.
            # If either write fails, neither is committed; startup can then
            # mark a leftover claim uncertain instead of silently re-running.
            with self.repo.db.transaction() as conn:
                turn = self.repo.turns.create(**turn_kwargs, _conn=conn)
                self.repo.inbox.mark_consumed(request.inbox_event_ids, _conn=conn)
        else:
            turn = self.repo.turns.create(**turn_kwargs)
        host._current_turn_id = turn.id
        host._tool_effects.clear()
        host._current_request = request
        host._turn_tool_calls = 0
        host._turn_tool_names = []
        host._budget_stop = False
        host._partial_text = []
        host._tool_fingerprints = {}
        host._tool_args.clear()
        host._guard_repeat_streak = 0
        host._guard_fatal = None
        host._side_effects = SideEffectManager(
            self.repo,
            self.event_bus,
            session_id=self.session_id,
            turn_id=turn.id,
            task_id=turn.task_id,
            delivery_id=turn.source_delivery_id,
        )
        self.repo.turns.set_running(turn.id)
        self.set_status(SessionStatus.RUNNING.value)
        self.event_bus.emit(
            "turn_started", self.session_id, turn_id=turn.id,
            trigger=request.trigger, collaboration_id=request.collaboration_id,
            chain_depth=turn.chain_depth, trace_id=turn.trace_id,
            correlation_id=turn.correlation_id, causation_id=turn.causation_id,
            root_turn_id=turn.root_turn_id,
        )
        payload = self.message_payload(turn, "processing")
        if payload is not None:
            self.event_bus.emit("message.processing", self.session_id, **payload)
        return turn

    # ---- 3. 轮次完成 -----------------------------------------------------
    def finish_completed(
        self, turn: Turn, usage: dict[str, Any], *, output_message_id: str | None = None,
    ) -> None:
        clear_execution_identity()
        self.repo.turns.finish(turn.id, TurnStatus.COMPLETED.value, usage=usage)
        # 原文这里直接写 sessions.status（不发事件），随后 _run_agent 末尾
        # 还会再走一次 set_status(IDLE) 发事件。两次写入都要保留。
        self.repo.sessions.set_status(self.session_id, SessionStatus.IDLE.value)
        extra = {"output_message_id": output_message_id} if output_message_id else {}
        payload = self.message_payload(turn, "completed", **extra)
        if payload is not None:
            self.event_bus.emit("message.completed", self.session_id, **payload)

    # ---- 4. 取消 ---------------------------------------------------------
    def cancel_current(self) -> bool:
        host = self.host
        task = host._turn_task
        if task is not None and not task.done():
            adapter = host._adapter
            if adapter is not None and (host._cancel_task is None or host._cancel_task.done()):
                host._cancel_task = asyncio.create_task(adapter.cancel())
            task.cancel()
            return True
        return False

    async def drain_current(self, timeout: float) -> bool:
        """Wait for the in-flight turn to finish within timeout seconds."""
        task = self.host._turn_task
        if task is None or task.done():
            return True
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            return False

    # ---- 5. 收尾（取消 / 异常 / 失败） -----------------------------------
    def finalize_cancelled(self, turn: Turn, request: Any) -> None:
        clear_execution_identity()
        host = self.host
        finalizer = self.finalizer
        budget_stop = host._budget_stop
        host._budget_stop = False
        finalizer.mark_tools_cancelled()
        finalizer.mark_effects_uncertain(turn.id, "轮次取消，外部操作结果未知")
        host._clear_effects()
        if budget_stop:
            finalizer.finish_turn(
                turn.id, TurnStatus.CANCELLED.value,
                error="任务预算在轮次内达到上限，已暂停",
            )
            self.set_status(SessionStatus.PAUSED.value)
            finalizer.emit_finished(turn, request, TurnStatus.CANCELLED.value, budget_stop=True)
            finalizer.dispose_delivery(request, "requeue", "任务预算暂停，等待恢复")
            # 预算暂停不是消息终止：投递已回队列，消息状态退回"已投递"，
            # 否则前端会一直显示处理中。
            payload = self.message_payload(turn, "delivered", reason="budget_paused")
            if payload is not None:
                self.event_bus.emit("message.delivered", self.session_id, **payload)
            return
        finalizer.finish_turn(turn.id, TurnStatus.CANCELLED.value, error="用户停止")
        host._append_note("本轮已由用户停止；已保存的工具调用记录保留。", turn_id=turn.id)
        self.set_status(SessionStatus.IDLE.value)
        finalizer.emit_finished(turn, request, TurnStatus.CANCELLED.value)
        finalizer.dispose_delivery(request, "fail", "用户停止，投递未完成")
        payload = self.message_payload(turn, "cancelled", reason="用户停止")
        if payload is not None:
            self.event_bus.emit("message.cancelled", self.session_id, **payload)

    def finalize_failed(self, turn: Turn, request: Any, exc: BaseException) -> None:
        """Backward-compatible wrapper over :meth:`finalize_error`."""
        self.finalize_error(turn, request, exc)

    def finalize_error(self, turn: Turn, request: Any, exc: BaseException) -> None:
        import os

        host = self.host
        if turn.id in host._finalized_turn_ids:
            return
        host._finalized_turn_ids.add(turn.id)
        clear_execution_identity()
        self._finalize_body(turn, request, exc)

    def _finalize_body(self, turn: Turn, request: Any, exc: BaseException) -> None:
        """Unified failure / interrupt finalization (H1 contract §1–§3, §7).

        Kept idempotent: a duplicated finalize call for the same turn does not
        write a second partial message or a second error row.
        """
        host = self.host
        interrupted = False
        status = ""

        if is_cancellation(exc):
            self.finalize_cancelled(turn, request)
            return

        # 1. Resolve the structured error object.
        if isinstance(exc, RequestInterrupted):
            # G4/L1：模型请求可恢复失败（SDK 无法安全单请求重试）→ 可恢复
            # interrupted（人工续跑），即使无流式部分输出。
            error = exc.error
            partial_text = "".join(host._partial_text)
            interrupted = True
            status = TurnStatus.INTERRUPTED.value
        elif isinstance(exc, RetryExhausted):
            error = exc.last_error
        elif isinstance(exc, GuardBlockedError):
            error = exc.error
        else:
            model_config = host._current_model_config
            error = _classify_runtime_error(
                exc, model_config, session_id=self.session_id, turn_id=turn.id,
            )
            interrupted = False
            status = ""

        # 2. INTERRUPTED vs FAILED: partial output plus a transient/retryable
        #    cause keeps the resumable INTERRUPTED state; everything else FAILED.
        # （RequestInterrupted 已在上面置 interrupted=True——不重算覆盖）
        if not interrupted:
            partial_text = "".join(host._partial_text)
            transient = {"Connection", "Timeout", "RemoteProtocol", "IncompleteStream", "ServerError"}
            interrupted = bool(partial_text.strip()) and (
                error.retryable or error.category in transient
            )
            status = TurnStatus.INTERRUPTED.value if interrupted else TurnStatus.FAILED.value

        # 3. Persist partial output once, before any status/error write.
        partial_saved = False
        partial_chars = 0
        if partial_text.strip():
            msg = self.repo.messages.add(
                message_id=new_id("msg"), session_id=self.session_id, turn_id=turn.id,
                role=MessageRole.ASSISTANT.value, kind=MessageKind.TEXT.value, content=partial_text,
                metadata={
                    "interrupted": True,
                    "partial": True,
                    "turn_status": status,
                    "finish_reason": error.category,
                    "turn_id": turn.id,
                },
            )
            self.event_bus.emit("message_added", self.session_id, message=dataclasses.asdict(msg))
            self.event_bus.emit(
                "assistant_interrupted", self.session_id, turn_id=turn.id,
                text=partial_text, saved=True,
            )
            partial_saved = True
            partial_chars = len(partial_text)

        # 4. Finish the turn with a Chinese summary; raw stack stays in payload.
        suggestion = error.suggestions_zh[0] if error.suggestions_zh else ""
        summary = f"{error.title_zh}。{suggestion}".strip("。 ") if suggestion else error.title_zh
        finalizer = self.finalizer
        finalizer.mark_tools_cancelled()
        finalizer.finish_turn(turn.id, status, error=summary)

        # 5. Persist the structured error and broadcast it.
        payload = error.to_dict()
        payload.update({
            "turn_status": status,
            "partial_text_saved": partial_saved,
            "partial_chars": partial_chars,
            "provider": error.provider,
            "model": error.model,
            "session_id": self.session_id,
            "turn_id": turn.id,
        })
        self.repo.turn_errors.add(self.session_id, turn.id, payload)
        self.event_bus.emit("turn_error", self.session_id, turn_id=turn.id, payload=payload)

        # 6. Connection state by category (no message substring guessing).
        if error.category in ("Authentication", "Authorization"):
            self.set_connection("auth_expired" if host._current_api_key else "auth_missing")
        else:
            self.set_connection("disconnected")

        # 7. Session status: INTERRUPTED stays IDLE (user may continue with a
        #    fresh request); FAILED marks the session failed.
        self.set_status(SessionStatus.IDLE.value if interrupted else SessionStatus.FAILED.value)

        # 8. Note carries Chinese guidance only; the English chain/traceback
        #    lives in the turn_errors payload and the error card.
        verb = "中断" if interrupted else "执行失败"
        host._append_note(f"本轮{verb}：{error.title_zh}。{suggestion}", turn_id=turn.id)

        # 9. External effects are uncertain only when a tool actually ran.
        tool_rows = self.repo.tool_calls.list_by_turn(turn.id)
        if tool_rows:
            self.repo.external_effects.mark_turn_uncertain(
                turn.id, f"轮次{verb}，外部操作结果未知",
            )
        host._clear_effects()

        # 10. turn_finished with the new optional diagnostic fields.
        finalizer.emit_finished(
            turn, request, status,
            error=summary,
            error_category=error.category, request_id=error.request_id,
            retryable=error.retryable,
        )

        finalizer.dispose_delivery(request, "uncertain" if tool_rows else "fail", summary)
        payload = self.message_payload(turn, "failed", error=summary)
        if payload is not None:
            self.event_bus.emit("message.failed", self.session_id, **payload)

def _classify_runtime_error(
    exc: BaseException, model_config: Any, *, session_id: str, turn_id: str,
):
    """Map runtime control-flow errors to user-facing structured errors."""
    from agent_workbench.runtime.context_manager import ContextForceBlockedError

    if isinstance(exc, ContextForceBlockedError):
        reason = str(getattr(exc, "reason", "") or "")
        retry_after_s = float(getattr(exc, "retry_after_s", 0.0) or 0.0)
        cooldown_left = int(retry_after_s + 0.999) if retry_after_s > 0 else 0
        if reason == "cooldown_still_over_limit":
            explanation = (
                "上下文仍达到 90% 强制保护阈值，且当前处于上一次阻断后的冷却期；"
                f"为避免溢出，本轮继续阻止模型调用（冷却剩余约 {cooldown_left} 秒），未产生模型输出。"
                "冷却期内不会重复弹全局阻断提示，但本次请求会直接返回本错误作为明确反馈。"
            )
        else:
            explanation = (
                "上下文达到 90% 强制保护阈值，本轮强制压缩失败或压缩后仍超阈值；"
                "系统已阻止本轮模型调用以防溢出，未产生模型输出。随后进入阻断冷却期，"
                "避免每条新消息都重复触发注定失败的压缩。"
            )
            if cooldown_left > 0:
                explanation += f"（阻断冷却剩余约 {cooldown_left} 秒）"
        return build_catalog_error(
            "ContextLength",
            code="context_force_blocked",
            message_raw=f"{type(exc).__name__}: {exc}",
            provider=getattr(model_config, "provider", None),
            model=getattr(model_config, "model_id", None),
            session_id=session_id,
            turn_id=turn_id,
            explanation_zh=explanation,
            suggestions_zh=[
                "直接重试：冷却期结束后下一轮会在 turn 边界自动重新尝试强制压缩",
                "在 设置 → 上下文管理 开启「暂停自动压缩」止损；保存任意设置会立即重置冷却",
                "降低保留消息数（keep_messages）、提高 force_fraction，或检查模型可用性/切换 builtin 执行器；必要时暂时关闭 ContextManager 或新建会话",
            ],
        )
    return classify(
        exc,
        provider=getattr(model_config, "provider", None),
        model=getattr(model_config, "model_id", None),
        session_id=session_id,
        turn_id=turn_id,
    )
