"""Runtime 关键指标（P0-2）。

进程内轻量计数器 + 仪表，补齐 ``/system/stats`` 之外的运行时可观测性：

* 推理 / 工具并发信号量的等待次数、等待耗时、当前持有与排队数；
* 各会话 worker 队列深度（由 ``RuntimeManager.metrics_snapshot`` 汇总）；
* 投递积压（由 ``DeliveryRepository.status_counts`` 汇总）；
* watchdog 补偿次数（``RuntimeManager._watchdog_loop`` 记录）；
* 工具输出截断次数、静态注入预算裁剪次数。

全部是只读快照语义：不写数据库、不触发任何执行、不包含用户内容。
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Any


class RuntimeMetrics:
    """线程内（asyncio 单线程）轻量指标容器，快照可直接 JSON 序列化。"""

    def __init__(self, *, max_samples: int = 256) -> None:
        self.started_at = time.time()
        self._counters: dict[str, int] = {}
        self._gauges: dict[str, int] = {}
        self._timings: dict[str, deque[float]] = {}
        self._meta: dict[str, Any] = {}
        self._max_samples = max(8, int(max_samples))

    # ---- 写入 -------------------------------------------------------------
    def inc(self, name: str, amount: int = 1) -> None:
        delta = int(amount)
        if delta:
            self._counters[name] = int(self._counters.get(name, 0)) + delta

    def set_gauge(self, name: str, value: int) -> None:
        self._gauges[name] = int(value)

    def observe_ms(self, name: str, ms: float) -> None:
        bucket = self._timings.get(name)
        if bucket is None:
            bucket = deque(maxlen=self._max_samples)
            self._timings[name] = bucket
        bucket.append(max(0.0, float(ms)))

    def set_meta(self, name: str, value: Any) -> None:
        self._meta[name] = value

    # ---- 读取 -------------------------------------------------------------
    @property
    def counters(self) -> dict[str, int]:
        return self._counters

    @property
    def gauges(self) -> dict[str, int]:
        return self._gauges

    @staticmethod
    def _quantile(sorted_values: list[float], q: float) -> float:
        """线性插值分位数（与 numpy 默认线性法一致），空样本由调用方兜底。"""
        if not sorted_values:
            return 0.0
        if len(sorted_values) == 1:
            return sorted_values[0]
        rank = max(0.0, min(1.0, q)) * (len(sorted_values) - 1)
        lower = int(rank)
        upper = min(len(sorted_values) - 1, lower + 1)
        fraction = rank - lower
        return sorted_values[lower] + (sorted_values[upper] - sorted_values[lower]) * fraction

    def timing_summary(self, name: str) -> dict[str, Any]:
        bucket = self._timings.get(name)
        if not bucket:
            return {
                "count": 0, "avg": 0.0, "max": 0.0,
                "p50": 0.0, "p95": 0.0, "p99": 0.0,
            }
        values = list(bucket)
        ordered = sorted(values)
        return {
            "count": len(values),
            "avg": round(sum(values) / len(values), 2),
            "max": round(max(values), 2),
            "p50": round(self._quantile(ordered, 0.50), 2),
            "p95": round(self._quantile(ordered, 0.95), 2),
            "p99": round(self._quantile(ordered, 0.99), 2),
        }

    def snapshot(self) -> dict[str, Any]:
        return {
            "gauges": dict(self._gauges),
            "counters": dict(self._counters),
            "timings_ms": {name: self.timing_summary(name) for name in self._timings},
            "meta": dict(self._meta),
            "uptime_ms": int((time.time() - self.started_at) * 1000),
        }


def semaphore_summary(metrics: RuntimeMetrics, prefix: str) -> dict[str, Any]:
    """把某个 ``InstrumentedSemaphore`` 的指标整理成稳定字段。"""
    gauges = metrics.gauges
    counters = metrics.counters
    return {
        "limit": int(gauges.get(f"{prefix}.limit", 0)),
        "in_use": int(gauges.get(f"{prefix}.in_use", 0)),
        "waiting": int(gauges.get(f"{prefix}.waiting", 0)),
        "acquired_total": int(counters.get(f"{prefix}.acquired_total", 0)),
        "waited_total": int(counters.get(f"{prefix}.waited_total", 0)),
        "wait_ms": metrics.timing_summary(f"{prefix}.wait_ms"),
    }


class InstrumentedSemaphore:
    """``asyncio.Semaphore`` 的可观测包装。

    只代理 ``async with`` / ``acquire`` / ``release`` 与只读状态，不改变
    原有并发语义；调用方仍按 ``async with self.semaphore:`` 使用。
    """

    def __init__(self, value: int, metrics: RuntimeMetrics, prefix: str) -> None:
        limit = max(1, int(value))
        self._sem = asyncio.Semaphore(limit)
        self._metrics = metrics
        self._prefix = prefix
        self._limit = limit
        self._waiting = 0
        self._in_use = 0
        metrics.set_gauge(f"{prefix}.limit", limit)
        metrics.set_gauge(f"{prefix}.waiting", 0)
        metrics.set_gauge(f"{prefix}.in_use", 0)

    @property
    def limit(self) -> int:
        return self._limit

    @property
    def waiting(self) -> int:
        return self._waiting

    @property
    def in_use(self) -> int:
        return self._in_use

    def locked(self) -> bool:
        return self._sem.locked()

    def _publish(self) -> None:
        self._metrics.set_gauge(f"{self._prefix}.waiting", self._waiting)
        self._metrics.set_gauge(f"{self._prefix}.in_use", self._in_use)

    async def acquire(self) -> bool:
        self._waiting += 1
        self._publish()
        started = time.perf_counter()
        try:
            await self._sem.acquire()
        finally:
            waited_ms = (time.perf_counter() - started) * 1000.0
            self._waiting = max(0, self._waiting - 1)
            self._metrics.observe_ms(f"{self._prefix}.wait_ms", waited_ms)
            if waited_ms >= 1.0:
                self._metrics.inc(f"{self._prefix}.waited_total")
        self._in_use += 1
        self._metrics.inc(f"{self._prefix}.acquired_total")
        self._publish()
        return True

    def release(self) -> None:
        self._in_use = max(0, self._in_use - 1)
        self._publish()
        self._sem.release()

    async def __aenter__(self) -> "InstrumentedSemaphore":
        await self.acquire()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        self.release()
        return False