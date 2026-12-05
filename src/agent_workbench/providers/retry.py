"""Retry policy, exponential backoff with jitter, per-provider token bucket.

Provider-agnostic and runtime-free: this module only wraps a single async
operation with rate limiting and bounded retries. The side-effect guard lives
here too: an operation whose external effects are uncertain or non-idempotent
must not be retried automatically.
"""

from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Protocol

from agent_workbench.providers.errors import AgentError, classify, is_cancellation


# Categories where an automatic retry may be considered at all. Adapter errors
# are included only when the classifier marks them explicitly transient.
RETRYABLE_CATEGORIES = {
    "Connection",
    "Timeout",
    "RemoteProtocol",
    "IncompleteStream",
    "RateLimit",
    "BurstProtection",
    "ServerError",
    "Adapter",
}


# ---------------------------------------------------------------------------
# Side-effect state passed in by the runtime wiring (next wave).
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class SideEffectState:
    """Truth about external effects recorded for the current turn."""

    has_uncertain: bool = False
    has_non_idempotent_write: bool = False


def _side_effects_blocked(side_effects: Any) -> bool:
    if side_effects is None:
        return False
    return bool(getattr(side_effects, "has_uncertain", False)) or bool(
        getattr(side_effects, "has_non_idempotent_write", False)
    )


# ---------------------------------------------------------------------------
# Retry policy
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class RetryPolicy:
    attempts: int = 3
    base_delay_s: float = 0.5
    max_delay_s: float = 8.0
    jitter_ratio: float = 0.2
    respect_retry_after: bool = True
    cap_total_s: float = 60.0

    @classmethod
    def from_params(cls, params: dict[str, Any] | None) -> "RetryPolicy":
        """Build a policy from ``params["retry"]``; invalid values fall back to defaults."""
        defaults = cls()
        raw = (params or {}).get("retry")
        if not isinstance(raw, dict):
            return defaults

        def _number(name: str, default: float) -> float:
            value = raw.get(name, default)
            try:
                number = float(value)
            except (TypeError, ValueError):
                return default
            return number if number >= 0 else default

        attempts = raw.get("attempts", defaults.attempts)
        try:
            attempts = int(attempts)
        except (TypeError, ValueError):
            attempts = defaults.attempts
        attempts = max(1, attempts)

        return cls(
            attempts=attempts,
            base_delay_s=_number("base_delay_s", defaults.base_delay_s),
            max_delay_s=_number("max_delay_s", defaults.max_delay_s),
            jitter_ratio=min(max(_number("jitter_ratio", defaults.jitter_ratio), 0.0), 1.0),
            respect_retry_after=bool(raw.get("respect_retry_after", defaults.respect_retry_after)),
            cap_total_s=_number("cap_total_s", defaults.cap_total_s),
        )


def backoff_delay(
    attempt: int,
    policy: RetryPolicy,
    *,
    retry_after: float | None = None,
    rand: random.Random | None = None,
) -> float:
    """Exponential backoff capped at ``max_delay_s`` with symmetric jitter.

    ``retry_after`` (seconds, from the provider's Retry-After header) wins when
    ``respect_retry_after`` is enabled; the whole delay is capped at
    ``cap_total_s``.
    """
    rng = rand or random.Random()
    exp = policy.base_delay_s * (2 ** max(attempt - 1, 0))
    exp = min(exp, policy.max_delay_s)
    jitter = 1.0 + rng.uniform(-policy.jitter_ratio, policy.jitter_ratio)
    delay = exp * jitter
    if policy.respect_retry_after and retry_after is not None:
        try:
            wait = float(retry_after)
        except (TypeError, ValueError):
            wait = 0.0
        if wait > 0:
            delay = max(delay, wait)
    delay = min(delay, policy.cap_total_s)
    return max(0.0, delay)


# ---------------------------------------------------------------------------
# Token bucket (event-loop time, no busy wait)
# ---------------------------------------------------------------------------


class TokenBucket:
    """Rate limiter keyed on the asyncio loop clock, not wall time."""

    def __init__(self, rate_per_s: float, burst: float) -> None:
        self.rate_per_s = max(rate_per_s, 1e-9)
        self.burst = max(burst, 1.0)
        self._tokens = self.burst
        self._last: float | None = None
        self._lock = asyncio.Lock()

    def _refill(self, now: float) -> None:
        if self._last is None:
            self._last = now
            return
        elapsed = now - self._last
        if elapsed > 0:
            self._tokens = min(self.burst, self._tokens + elapsed * self.rate_per_s)
            self._last = now

    async def acquire(self, tokens: float = 1.0, *, timeout: float | None = None) -> bool:
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout
        async with self._lock:
            while True:
                now = loop.time()
                self._refill(now)
                if self._tokens >= tokens:
                    self._tokens -= tokens
                    return True
                if deadline is not None and now >= deadline:
                    return False
                deficit = tokens - self._tokens
                wait = deficit / self.rate_per_s
                if deadline is not None:
                    wait = min(wait, max(deadline - now, 0.0))
                await asyncio.sleep(wait)

    def try_acquire(self, tokens: float = 1.0) -> bool:
        loop = asyncio.get_running_loop()
        now = loop.time()
        self._refill(now)
        if self._tokens >= tokens:
            self._tokens -= tokens
            return True
        return False

    def available(self) -> float:
        loop = asyncio.get_running_loop()
        self._refill(loop.time())
        return self._tokens


class ProviderLimiters:
    """Process-level shared token buckets, one per provider + base_url."""

    _instance: "ProviderLimiters | None" = None

    def __init__(self) -> None:
        self._buckets: dict[str, TokenBucket] = {}

    @classmethod
    def instance(cls) -> "ProviderLimiters":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def for_key(
        self,
        provider: str,
        base_url: str | None,
        params: dict[str, Any] | None,
    ) -> TokenBucket:
        params = params or {}
        try:
            rate = float(params.get("rate_limit_per_s", 2.0))
        except (TypeError, ValueError):
            rate = 2.0
        try:
            burst = float(params.get("burst", 4))
        except (TypeError, ValueError):
            burst = 4.0
        rate = max(rate, 1e-9)
        burst = max(burst, 1.0)

        key = f"{provider}|{(base_url or '').strip()}"
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = TokenBucket(rate, burst)
            self._buckets[key] = bucket
        return bucket

    def reset_for_tests(self) -> None:
        self._buckets.clear()


# ---------------------------------------------------------------------------
# Retry decision and runner
# ---------------------------------------------------------------------------


class RetryExhausted(Exception):
    """Raised when retries are exhausted; ``last_error`` carries the structured error."""

    def __init__(self, last_error: AgentError) -> None:
        super().__init__(f"重试耗尽：{last_error.title_zh} ({last_error.code})")
        self.last_error = last_error


class RequestInterrupted(Exception):
    """G4/L1：模型请求可恢复失败（SDK 无法安全单请求重试）→ 可恢复 interrupted。

    API 适配器（pydantic-ai）conversation 跨 attempt 复用且 UserPromptNode
    每次把用户 prompt 追加进历史——自动重试会重复注入原话。按指令 §4.1
    不得伪装成请求级重试：转可恢复 interrupted（人工续跑），由 turn 生命周期
    映射为 INTERRUPTED（非 FAILED）。
    """

    def __init__(self, error: AgentError) -> None:
        super().__init__(f"模型请求可恢复失败：{error.title_zh}")
        self.error = error


def should_retry(error: AgentError, *, side_effects: Any = None) -> bool:
    """Decide whether an automatic retry is allowed.

    Uncertain or non-idempotent external effects block automatic retry: the
    operation can only be recovered manually after verification.
    """
    if _side_effects_blocked(side_effects):
        return False
    if error.category not in RETRYABLE_CATEGORIES:
        return False
    return bool(error.retryable)


Classifier = Callable[[BaseException], AgentError]
Operation = Callable[[], Awaitable[Any]]
OnRetry = Callable[[AgentError, int, float], None]


def _default_classifier(exc: BaseException) -> AgentError:
    return classify(exc)


async def run_with_retry(
    operation: Operation,
    *,
    policy: RetryPolicy,
    limiter: TokenBucket,
    classifier: Classifier | None = None,
    on_retry: OnRetry | None = None,
    side_effects: Any = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> Any:
    """Run ``operation`` behind the limiter, retrying per policy.

    Raises ``RetryExhausted`` with the last structured ``AgentError`` when the
    retry budget is spent. Cancellation propagates unchanged.
    """
    classify_exc = classifier or _default_classifier
    last_error: AgentError | None = None

    for attempt in range(1, policy.attempts + 1):
        await limiter.acquire()
        try:
            return await operation()
        except BaseException as exc:  # noqa: BLE001 - classified below
            if is_cancellation(exc):
                raise
            last_error = classify_exc(exc)
            if not should_retry(last_error, side_effects=side_effects):
                raise RetryExhausted(last_error) from exc
            if attempt >= policy.attempts:
                raise RetryExhausted(last_error) from exc
            delay = backoff_delay(attempt, policy)
            if on_retry is not None:
                on_retry(last_error, attempt, delay)
            await sleep(delay)

    # Unreachable: the loop either returns or raises, but keeps mypy happy.
    raise RetryExhausted(last_error or AgentError(
        category="Unknown", code="unknown", message_raw="", exception_type="",
    ))
