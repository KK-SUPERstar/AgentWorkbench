"""轮次收尾（TurnFinalizer）。

R1 目的：把原先散在 ``SessionWorker._finalize_cancelled`` / ``_finalize_error`` 里的
**重复尾序列**（工具取消、轮次落终态、``turn_finished`` 广播、投递善后）收成一处，
保证取消 / 异常 / 失败 / 预算 / 恢复五类路径共用同一段代码。

严格约束（R1 不允许改行为）：

* 只搬运**完全相同的语句**，不新增判断、不改变顺序、不改写错误文本；
* 决策仍留在 ``SessionWorker``（是否 interrupted、是否预算暂停、是否 uncertain），
  TurnFinalizer 只执行"怎么收尾"；
* 因此本模块没有任何 import 自 ``session_worker``，只通过 ``host`` 访问既有属性。
"""

from __future__ import annotations

from typing import Any, Literal, Protocol

DeliveryDisposition = Literal["requeue", "fail", "uncertain"]


class FinalizerHost(Protocol):
    """SessionWorker 提供给收尾器的最小接口（全部是既有属性/方法）。"""

    repo: Any
    event_bus: Any
    bus: Any
    session_id: str


class TurnFinalizer:
    def __init__(self, host: FinalizerHost):
        self.host = host

    # ---- 1. 工具与副作用 -------------------------------------------------
    def mark_tools_cancelled(self) -> None:
        """把该会话仍在 running 的工具调用标记为 cancelled（与原逻辑一致）。"""
        self.host.repo.tool_calls.mark_running_as_cancelled(self.host.session_id)

    def mark_effects_uncertain(self, turn_id: str, reason: str) -> None:
        self.host.repo.external_effects.mark_turn_uncertain(turn_id, reason)

    # ---- 2. 轮次落终态 ---------------------------------------------------
    def finish_turn(self, turn_id: str, status: str, *, error: str | None = None) -> None:
        self.host.repo.turns.finish(turn_id, status, error=error)

    # ---- 3. 终态广播 -----------------------------------------------------
    def emit_finished(self, turn: Any, request: Any, status: str, **extra: Any) -> None:
        """广播 ``turn_finished``，统一携带链路追踪字段（顺序与原文一致）。"""
        self.host.event_bus.emit(
            "turn_finished",
            self.host.session_id,
            turn_id=turn.id,
            status=status,
            collaboration_id=request.collaboration_id,
            chain_depth=turn.chain_depth,
            trace_id=turn.trace_id,
            correlation_id=turn.correlation_id,
            causation_id=turn.causation_id,
            root_turn_id=turn.root_turn_id,
            **extra,
        )

    # ---- 4. 投递善后 -----------------------------------------------------
    def dispose_delivery(
        self,
        request: Any,
        disposition: DeliveryDisposition,
        message: str,
    ) -> None:
        delivery_id = getattr(request, "delivery_id", None)
        if not delivery_id:
            return
        expected_attempt = getattr(request, "delivery_attempt", None)
        if disposition == "requeue":
            self.host.bus.requeue(
                delivery_id, message, expected_attempt=expected_attempt
            )
        elif disposition == "uncertain":
            self.host.bus.mark_uncertain(
                delivery_id, message, expected_attempt=expected_attempt
            )
        else:
            self.host.bus.mark_failed(
                delivery_id, message, expected_attempt=expected_attempt
            )
