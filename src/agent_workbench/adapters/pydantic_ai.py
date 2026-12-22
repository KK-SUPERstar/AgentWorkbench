from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any, Callable

from pydantic_ai import (
    AgentRunResultEvent,
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    PartDeltaEvent,
    PartStartEvent,
)
from pydantic_ai.messages import TextPart, TextPartDelta

from agent_workbench.adapters.base import AgentAdapter
from agent_workbench.domain.entities import ModelConfig, Session
from agent_workbench.providers.errors import AgentError, classify
from agent_workbench.providers.retry import (
    ProviderLimiters,
    RequestInterrupted,
    RetryExhausted,
    RetryPolicy,
    SideEffectState,
    should_retry,
)

from agent_workbench.runtime.agent_builder import build_agent
from agent_workbench.tools.context import SessionDeps
from agent_workbench.tools.truncation import cap_tool_output

# 缺陷 10 修复：后端模型服务入口真实请求计数（手动操作零 Token 验收依据）。
_model_request_count = 0


def backend_model_request_count() -> int:
    """后端模型请求总数（每次 agent.run_stream_events 调用 +1）。"""
    return _model_request_count


def reset_backend_model_request_count() -> None:
    global _model_request_count
    _model_request_count = 0


class _LiveSideEffects:
    """Mutable proxy read by ``should_retry`` on every retry decision.

    The retry runner holds one object and reads ``has_uncertain`` /
    ``has_non_idempotent_write`` attributes each time; a proxy lets those
    reflect the turn's current state (already-streamed output, side-effect
    manager verdict) rather than a snapshot taken before the first attempt.
    """

    def __init__(self, read_state: Callable[[], SideEffectState]):
        self._read_state = read_state

    @property
    def has_uncertain(self) -> bool:
        state = self._read_state()
        return state.has_uncertain

    @property
    def has_non_idempotent_write(self) -> bool:
        state = self._read_state()
        return state.has_non_idempotent_write


class PydanticAIAdapter(AgentAdapter):
    """API Agent adapter. Pydantic AI is an implementation detail behind this class."""

    def __init__(
        self,
        *,
        session: Session,
        model_config: ModelConfig,
        api_key: str,
        deps: SessionDeps,
        conversation: Any,
        inference_semaphore: asyncio.Semaphore | None = None,
        turn_id: str | None = None,
        side_effect_state_provider: Callable[[], SideEffectState] | None = None,
    ):
        super().__init__()
        self.session = session
        self.model_config = model_config
        self.api_key = api_key
        self.deps = deps
        self.conversation = conversation
        self.semaphore = inference_semaphore
        self.turn_id = turn_id
        self._side_effect_state_provider = side_effect_state_provider
        self.result: Any | None = None
        self.usage: Any | None = None
        self._task: asyncio.Task | None = None
        self._text: list[str] = []
        self._output: str = ""
        self._last_error: AgentError | None = None
        self._emitted_output = False

    # -- read-only runtime inspection (H1 contract) -------------------------

    @property
    def partial_text(self) -> str:
        """Text accumulated across every attempt so far."""
        return "".join(self._text)

    @property
    def emitted_output(self) -> bool:
        """True once any text delta or tool call/result has streamed out."""
        return self._emitted_output

    @property
    def last_error(self) -> AgentError | None:
        return self._last_error

    async def send_message(self, message: str) -> None:
        if self._task is not None and not self._task.done():
            raise RuntimeError("该适配器已有进行中的请求")
        self._text.clear()
        self._output = ""
        self.result = None
        self.usage = None
        self._last_error = None
        self._emitted_output = False
        self._status = "running"
        self.deps.active_user_message = message
        self._task = asyncio.create_task(self._run(message), name=f"adapter-{self.session.id}")

    # -- classification / side-effect bridge ------------------------------

    def _classify(self, exc: BaseException) -> AgentError:
        return classify(
            exc,
            provider=self.model_config.provider,
            model=self.model_config.model_id,
            session_id=self.session.id,
            turn_id=self.turn_id,
        )

    def _read_side_effects(self) -> SideEffectState:
        state = SideEffectState()
        if self._side_effect_state_provider is not None:
            external = self._side_effect_state_provider()
            if isinstance(external, SideEffectState):
                state.has_uncertain = external.has_uncertain
                state.has_non_idempotent_write = external.has_non_idempotent_write
        # Hard boundary: any streamed output blocks automatic replay, because a
        # second attempt would duplicate text or re-run a tool side effect.
        if self._emitted_output:
            state.has_uncertain = True
        return state

    @staticmethod
    def _human_message(error: AgentError) -> str:
        if error.title_zh:
            return f"{error.title_zh}（{error.code}）"
        return f"{error.category}: {error.message_raw}"

    async def _run(self, message: str) -> None:
        try:
            if self.semaphore is not None:
                async with self.semaphore:
                    await self._run_with_retry(message)
            else:
                await self._run_with_retry(message)
        except asyncio.CancelledError:
            self._status = "cancelled"
            self._emit("cancelled", message="用户取消")
            raise
        except RequestInterrupted:
            # G4：可恢复 interrupted 直传 turn 生命周期（映射 INTERRUPTED），
            # 不当作 failed 重复发事件。
            raise
        except RetryExhausted as exc:
            self._last_error = exc.last_error
            self._status = "failed"
            self._emit(
                "failed",
                error=self._human_message(exc.last_error),
                error_payload=exc.last_error.to_dict(),
            )
            raise
        except Exception as exc:  # noqa: BLE001
            error = self._classify(exc)
            self._last_error = error
            self._status = "failed"
            self._emit(
                "failed",
                error=self._human_message(error),
                error_payload=error.to_dict(),
            )
            raise

    async def _run_with_retry(self, message: str) -> None:
        """G4/L1：模型请求级重试的诚实边界。

        pydantic-ai 的 conversation 对象跨 attempt 复用，且 UserPromptNode 每次
        run 都会把用户 prompt 追加进历史——SDK 无法"只重试当前模型请求"而不
        重复注入原话。按指令 §4.1：不得伪装成请求级重试。可恢复请求失败
        （无副作用、瞬时类）→ 明确进入可恢复 interrupted 状态（人工续跑），
        不自动重发；确定性/不可恢复错误 → 直接 failed。
        """
        policy = RetryPolicy.from_params(self.model_config.params)
        limiter = ProviderLimiters.instance().for_key(
            self.model_config.provider,
            self.model_config.base_url,
            self.model_config.params,
        )
        try:
            await limiter.acquire()
            await self._run_inner(message)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            error = self._classify(exc)
            side_effects = _LiveSideEffects(self._read_side_effects)
            if should_retry(error, side_effects=side_effects):
                # G4：无副作用 + 可恢复 → interrupted（人工续跑），不重复注入原话
                self._emit(
                    "adapter_interrupted",
                    category=error.category,
                    message_zh=error.title_zh,
                    reason="模型请求可恢复失败（SDK 无法安全重试单请求），"
                           "已进入可恢复状态，用户可续跑",
                )
                raise RequestInterrupted(error) from exc
            self._last_error = error
            self._status = "failed"
            self._emit(
                "failed",
                error=self._human_message(error),
                error_payload=error.to_dict(),
            )
            raise

    async def _run_inner(self, message: str) -> None:
        global _model_request_count
        _model_request_count += 1  # 缺陷 10：后端模型请求计数
        agent = build_agent(self.session, self.model_config, self.api_key, self.deps)
        self._emit("status", status="running")
        async with agent.run_stream_events(
            message,
            deps=self.deps,
            conversation=self.conversation,
        ) as events:
            async for event in events:
                if isinstance(event, PartStartEvent) and isinstance(event.part, TextPart):
                    initial = event.part.content or ""
                    if initial:
                        self._text.append(initial)
                        self._emitted_output = True
                        self._emit("text_delta", text=initial)
                elif isinstance(event, PartDeltaEvent) and isinstance(event.delta, TextPartDelta):
                    delta = event.delta.content_delta or ""
                    if delta:
                        self._text.append(delta)
                        self._emitted_output = True
                        self._emit("text_delta", text=delta)
                elif isinstance(event, FunctionToolCallEvent):
                    self._emitted_output = True
                    part = event.part
                    try:
                        args = part.args_as_dict()
                    except Exception:
                        args = part.args if isinstance(part.args, dict) else {"raw": str(part.args)}
                    self._emit(
                        "tool_call",
                        call_id=part.tool_call_id,
                        tool_name=part.tool_name,
                        args=args,
                    )
                elif isinstance(event, FunctionToolResultEvent):
                    self._emitted_output = True
                    part = event.part
                    content = event.content if event.content is not None else part.content
                    # P0-1 兜底：Harness 内置文件工具 / 未来绕过 registry 的工具也
                    # 不会把超大结果直接灌进事件流与模型上下文。
                    content = cap_tool_output(content)
                    self._emit(
                        "tool_result",
                        call_id=part.tool_call_id,
                        tool_name=part.tool_name,
                        content=content,
                        outcome=getattr(part, "outcome", None),
                    )
                elif isinstance(event, AgentRunResultEvent):
                    self.result = event.result
                    self.usage = event.result.usage
                    self._output = str(event.result.output or "".join(self._text))
        if self.result is None:
            raise RuntimeError("模型运行结束但没有返回最终结果")
        self._status = "completed"
        self._emit("completed", output=self._output, usage=self.usage_dict())

    async def wait_for_completion(self) -> None:
        if self._task is None:
            return
        await self._task

    async def get_output(self) -> str:
        return self._output

    async def get_status(self) -> str:
        return self._status

    async def cancel(self) -> None:
        task = self._task
        if task is not None and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task
        if self._status not in ("completed", "failed"):
            self._status = "cancelled"

    def usage_dict(self) -> dict[str, Any]:
        usage = self.usage
        if usage is None:
            return {}
        return {
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "reasoning_tokens": int(getattr(usage, "output_reasoning_tokens", 0) or 0),
            "requests": usage.requests,
            "tool_calls": usage.tool_calls,
            "cost": str(usage.cost) if usage.cost is not None else None,
            "details": usage.details,
        }
