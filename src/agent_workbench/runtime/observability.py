"""Runtime 可观测性与空闲扫描（P0-2）。

从 ``RuntimeManager`` 拆出的独立 Mixin：唤醒安全网（``scan_pending`` /
watchdog 循环）与运行时关键指标快照。拆分同时让 manager.py 保持在
``check_boundaries.py --strict-size`` 的 R2 目标行数以内。
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import time
from typing import Any

from agent_workbench.config import DEFAULT_IDLE_SCAN_INTERVAL, DEFAULT_PAUSE_TIMEOUT_SECONDS
from agent_workbench.domain.entities import utc_now
from agent_workbench.runtime.metrics import (
    InstrumentedSemaphore,
    RuntimeMetrics,
    semaphore_summary,
)
from agent_workbench.utils.redact import redact


class ObservabilityMixin:
    """由 ``RuntimeManager`` 继承；依赖实例上的 repo / bus / workers 等属性。"""

    def _init_observability(self, max_concurrent_inference: int) -> None:
        self.metrics = RuntimeMetrics()
        self.semaphore = InstrumentedSemaphore(
            max(1, max_concurrent_inference), self.metrics, "inference",
        )
        self.idle_scan_interval = DEFAULT_IDLE_SCAN_INTERVAL
        self.pause_timeout_s = DEFAULT_PAUSE_TIMEOUT_SECONDS
        self._pause_timeout_notified: set[str] = set()
        self._watchdog_task: asyncio.Task | None = None
        # R-02：上一份持久化指标快照（settings 表 runtime.metrics_last）。
        self._metrics_last_key = "runtime.metrics_last"
        self._metrics_history_key = "runtime.metrics_history"
        self._metrics_history_limit = 240
        try:
            self._last_persisted_metrics = self.repo.settings.get_json(
                self._metrics_last_key, None,
            )
        except Exception:  # noqa: BLE001
            self._last_persisted_metrics = None
        try:
            history = self.repo.settings.get_json(self._metrics_history_key, [])
            self._metrics_history = list(history) if isinstance(history, list) else []
        except Exception:  # noqa: BLE001
            self._metrics_history = []

    def scan_pause_timeouts(self, *, now: float | None = None) -> list[dict[str, Any]]:
        """D-2 最小闭环：暂停（blocked/need_info 或人工）/ 预算暂停超时提醒。

        默认行为是**等待人工处理**（不自动降级、不自动重分配、不静默重放）；
        当配置了 ``pause_timeout_s > 0`` 且 open 意图信号已等待超过阈值时，
        只在超时后发一次提醒事件（``pause_timeout``），不自动 resume。
        """
        timeout = float(getattr(self, "pause_timeout_s", 0) or 0)
        if timeout <= 0:
            return []
        epoch = time.time() if now is None else float(now)
        notified: list[dict[str, Any]] = []
        for group in self.repo.groups.list(status="paused"):
            signal = self.repo.groups.open_intent_signal(group.id, scope="group")
            waited = self._signal_age_seconds(signal, epoch) if signal else None
            key = f"group:{group.id}"
            if signal is not None and waited is not None and waited >= timeout:
                if key in self._pause_timeout_notified:
                    continue
                self._pause_timeout_notified.add(key)
                payload = {
                    "scope": "group", "group_id": group.id,
                    "signal_id": signal["id"], "signal_kind": signal["kind"],
                    "waited_s": round(waited, 1), "timeout_s": timeout,
                }
                self.event_bus.emit("group", None, status="pause_timeout", **payload)
                notified.append(payload)
            elif signal is None:
                self._pause_timeout_notified.discard(key)
        for collab in self.repo.collaborations.list(statuses=["paused"]):
            signal = self.repo.groups.open_intent_signal(collab.id, scope="collab")
            waited = self._signal_age_seconds(signal, epoch) if signal else None
            key = f"collab:{collab.id}"
            if signal is not None and waited is not None and waited >= timeout:
                if key in self._pause_timeout_notified:
                    continue
                self._pause_timeout_notified.add(key)
                payload = {
                    "scope": "collab", "collaboration_id": collab.id,
                    "signal_id": signal["id"], "signal_kind": signal["kind"],
                    "waited_s": round(waited, 1), "timeout_s": timeout,
                }
                self.event_bus.emit("collaboration", None, status="pause_timeout", **payload)
                notified.append(payload)
            elif signal is None:
                self._pause_timeout_notified.discard(key)
        if notified:
            self.metrics.inc("pause_timeout.notified_total", len(notified))
        return notified

    @staticmethod
    def _signal_age_seconds(signal: dict[str, Any], now_epoch: float) -> float | None:
        raw = str(signal.get("created_at") or "").strip()
        if not raw:
            return None
        try:
            stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return max(0.0, now_epoch - stamp.timestamp())

    async def scan_pending(self) -> list[str]:
        """Wake sessions with durable pending deliveries.

        This is a safety net for lost asyncio wake-ups. SQLite remains the
        source of truth; the scan itself never calls a model.
        """
        woken: list[str] = []
        for session in self.repo.sessions.list(include_archived=True):
            if session.archived or session.id in self.deleting_sessions:
                continue
            pending = self.repo.deliveries.pending_count(session.id)
            inbox_pending = self.repo.inbox.pending_count(session.id)
            collabs = self.repo.collaborations.active_for_session_all(session.id)
            if pending or inbox_pending or collabs:
                self.ensure_worker(session.id)
            if pending:
                await self.bus.notify_pending(session.id)
                woken.append(session.id)
            elif inbox_pending:
                woken.append(session.id)
        # 重启或丢失 asyncio wake 后重置唤醒订阅。
        self.subscriptions.scan_pending()
        return woken

    async def _watchdog_loop(self) -> None:
        while self._started:
            try:
                await asyncio.sleep(self.idle_scan_interval)
            except asyncio.CancelledError:
                return
            if not self._started:
                return
            try:
                woken = await self.scan_pending()
                paused_notified = self.scan_pause_timeouts()
                stage_timeouts: list[dict[str, Any]] = []
                if getattr(self, "planning", None) is not None:
                    try:
                        stage_timeouts = await self.planning.sweep_review_timeouts()
                    except Exception:  # noqa: BLE001 - timeout sweep is best effort
                        stage_timeouts = []
                permission_expired: list[dict[str, Any]] = []
                try:
                    from agent_workbench.runtime.permission_expiry import (
                        expire_overdue_permission_requests,
                    )

                    permission_expired = expire_overdue_permission_requests(
                        self.repo, self.event_bus,
                    )
                except Exception:  # noqa: BLE001 - best-effort sweep
                    permission_expired = []
                self.metrics.inc("watchdog.scans_total")
                self.metrics.inc("watchdog.compensated_sessions_total", len(woken))
                self.metrics.set_gauge("watchdog.last_woken_sessions", len(woken))
                self.metrics.set_meta("watchdog.last_run_at", utc_now())
                self._persist_metrics_snapshot()
                self.event_bus.emit(
                    "runtime", None, status="idle_scan",
                    interval_s=self.idle_scan_interval, woken_sessions=woken,
                    pause_timeouts=len(paused_notified),
                    stage_review_timeouts=len(stage_timeouts),
                    permission_expired=len(permission_expired),
                )
            except Exception as exc:  # noqa: BLE001
                self.event_bus.emit("error", None, message=f"空闲扫描失败：{redact(str(exc))}")

    def _persist_metrics_snapshot(self) -> dict[str, Any] | None:
        """R-02：写入最新快照 + 有界趋势历史（settings 表，无需新表）。"""
        try:
            snapshot = self.metrics_snapshot()
            persisted = {k: v for k, v in snapshot.items() if k != "last_persisted"}
            self.repo.settings.set_json(self._metrics_last_key, persisted)
            self._last_persisted_metrics = persisted
            record = {
                "at": persisted.get("generated_at"),
                "watchdog_scans_total": persisted["watchdog"]["scans_total"],
                "watchdog_compensated_sessions_total": persisted["watchdog"][
                    "compensated_sessions_total"
                ],
                "tool_output_capped_total": persisted["tool_output"].get("capped_total", 0),
                "context_budget_truncated_total": persisted["context_budget"]["truncated_total"],
                "deliveries_backlog": persisted["deliveries"]["backlog"],
                "inference_wait_ms": persisted["inference_semaphore"].get("wait_ms", {}),
                "tool_wait_ms": persisted["tool_semaphore"].get("wait_ms", {}),
                "turns_duration_ms": persisted["turns"]["duration_ms"],
            }
            history = list(getattr(self, "_metrics_history", []))
            history.append(record)
            history = history[-int(getattr(self, "_metrics_history_limit", 240)):]
            self._metrics_history = history
            self.repo.settings.set_json(self._metrics_history_key, history)
            return persisted
        except Exception:  # noqa: BLE001
            return None

    def metrics_snapshot(self) -> dict[str, Any]:
        """P0-2：运行时关键指标快照（只读，不触发执行）。

        覆盖文档要求的四类：队列深度、semaphore 等待、投递积压、watchdog
        补偿次数；另附工具并发/输出截断与静态注入预算计数。
        """
        from agent_workbench.tools.registry import tool_metrics_snapshot

        workers = self.workers
        pending_by_session = {
            session_id: worker.pending_count
            for session_id, worker in workers.items()
            if worker.pending_count > 0
        }
        busy_workers = sum(1 for worker in workers.values() if worker.current_turn_id)
        counts = self.repo.deliveries.status_counts()
        queued = int(counts.get("queued", 0))
        claimed = int(counts.get("claimed", 0))
        running = int(counts.get("running", 0))
        gauges = self.metrics.gauges
        counters = self.metrics.counters
        meta = self.metrics.snapshot()["meta"]
        tools = tool_metrics_snapshot()
        return {
            "available": True,
            "generated_at": utc_now(),
            "uptime_ms": self.metrics.snapshot()["uptime_ms"],
            "queues": {
                "workers": len(workers),
                "busy_workers": busy_workers,
                "queue_depth": sum(pending_by_session.values()),
                "max_worker_queue": max(pending_by_session.values(), default=0),
                "pending_by_session": pending_by_session,
            },
            "inference_semaphore": semaphore_summary(self.metrics, "inference"),
            "tool_semaphore": tools.get("semaphore", {}),
            "tool_output": tools.get("output", {}),
            "deliveries": {
                "backlog": queued + claimed + running,
                "queued": queued,
                "claimed": claimed,
                "running": running,
                "uncertain": int(counts.get("uncertain", 0)),
                "failed": int(counts.get("failed", 0)),
                "completed": int(counts.get("completed", 0)),
            },
            "watchdog": {
                "interval_s": self.idle_scan_interval,
                "scans_total": int(counters.get("watchdog.scans_total", 0)),
                "compensated_sessions_total": int(
                    counters.get("watchdog.compensated_sessions_total", 0)
                ),
                "last_woken_sessions": int(gauges.get("watchdog.last_woken_sessions", 0)),
                "last_run_at": meta.get("watchdog.last_run_at"),
                "pause_timeout_s": float(getattr(self, "pause_timeout_s", 0) or 0),
                "pause_timeout_notified_total": int(
                    counters.get("pause_timeout.notified_total", 0)
                ),
            },
            "context_budget": {
                "truncated_total": int(counters.get("context_budget.truncated_total", 0)),
                "last_audit": meta.get("context_budget.last_audit"),
            },
            "compaction": {
                "runs_total": int(counters.get("compaction.runs_total", 0)),
                "tokens_before_total": int(counters.get("compaction.tokens_before_total", 0)),
                "tokens_after_total": int(counters.get("compaction.tokens_after_total", 0)),
                "fallback_total": int(counters.get("compaction.fallbacks_total", 0)),
                "external_attempts_total": int(counters.get("compaction.external_attempts_total", 0)),
                "external_failures_total": int(counters.get("compaction.external_failures_total", 0)),
                "background_completed_total": int(counters.get("compaction.background_completed_total", 0)),
                "background_failures_total": int(counters.get("compaction.background_failures_total", 0)),
                "background_applied_total": int(counters.get("compaction.background_applied_total", 0)),
                "turn_boundary_forced_total": int(counters.get("compaction.turn_boundary_forced_total", 0)),
                "force_blocked_total": int(counters.get("compaction.force_blocked_total", 0)),
                "force_cooldown_skipped_total": int(counters.get("compaction.force_cooldown_skipped_total", 0)),
                "force_cooldown_blocked_total": int(counters.get("compaction.force_cooldown_blocked_total", 0)),
                "force_cooldown_reset_total": int(counters.get("compaction.force_cooldown_reset_total", 0)),
                "auto_compaction_paused_total": int(counters.get("compaction.auto_compaction_paused_total", 0)),
                "switch_latency_ms": self.metrics.timing_summary("compaction.switch_latency_ms"),
                "force_switch_ms": self.metrics.timing_summary("compaction.force_switch_ms"),
                "background_ms": self.metrics.timing_summary("compaction.background_ms"),
                "last_fraction_permille": int(gauges.get("compaction.last_fraction_permille", 0)),
                "last_tokens_before": int(gauges.get("compaction.last_tokens_before", 0)),
                "last_tokens_after": int(gauges.get("compaction.last_tokens_after", 0)),
                "last_audit": meta.get("compaction.last_audit"),
                "last_pressure": meta.get("compaction.last_pressure"),
                "manager": (
                    self.context_manager.snapshot()
                    if getattr(self, "context_manager", None) is not None
                    else None
                ),
            },
            "stage_sync": (
                self.planning.metrics()
                if getattr(self, "planning", None) is not None
                else {}
            ),
            "turns": {
                "duration_ms": self.metrics.timing_summary("turn.duration_ms"),
            },
            "metrics_history": {
                "count": len(getattr(self, "_metrics_history", [])),
                "recent": list(getattr(self, "_metrics_history", []))[-24:],
            },
            "last_persisted": getattr(self, "_last_persisted_metrics", None),
        }