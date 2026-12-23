from __future__ import annotations

from typing import Any

import asyncio
import logging

from agent_workbench.config import (
    DEFAULT_MAX_CONCURRENT_INFERENCE,
    memory_dir,
)
from agent_workbench.domain.entities import Task, Turn, utc_now
from agent_workbench.domain.enums import (
    CollaborationDirection,
    CollaborationMode,
    CollaborationStatus,
)
from agent_workbench.messaging.bus import DurableMessageBus
from agent_workbench.runtime.budget import (
    BudgetReport,
    TaskBudgetService,
    clear_budget_limits,
    raise_budget_limits,
)
from agent_workbench.runtime.collaboration_ops import CollaborationOpsMixin
from agent_workbench.runtime.control_plane import ControlPlaneMixin
from agent_workbench.runtime.conversation import ConversationManager
from agent_workbench.runtime.events import EventBus
from agent_workbench.runtime.group_ops import GroupOpsMixin
from agent_workbench.runtime.index_builder import IndexBuildCoordinator
from agent_workbench.runtime.memory import MemoryService
from agent_workbench.runtime.observability import ObservabilityMixin
from agent_workbench.runtime.outbox import OutboxMixin
from agent_workbench.runtime.signal_hub import CollaborationSignalHub
from agent_workbench.runtime.subscriptions import SubscriptionRuntime
from agent_workbench.runtime.task_planning_ops import TaskPlanningOpsMixin
from agent_workbench.security.credentials import CredentialStore
from agent_workbench.storage.repositories import Repository
from agent_workbench.utils.redact import redact

logger = logging.getLogger(__name__)


class RuntimeManager(
    CollaborationOpsMixin, GroupOpsMixin, ControlPlaneMixin, OutboxMixin,
    ObservabilityMixin, TaskPlanningOpsMixin,
):
    """Owns session workers, the global inference limit and collaboration relay.

    协作编排在 `runtime/collaboration_ops.py` 的 `CollaborationOpsMixin` 里；
    这里只保留会话调度主干与进程级生命周期。
    """

    def __init__(
        self,
        *,
        repo: Repository,
        credentials: CredentialStore,
        event_bus: EventBus,
        conversations: ConversationManager,
        max_concurrent_inference: int = DEFAULT_MAX_CONCURRENT_INFERENCE,
        memory: MemoryService | None = None,
        memory_context_provider: Any | None = None,
        memory_authorized_provider: Any | None = None,
        memory_record_provider: Any | None = None,
        usage_record_provider: Any | None = None,
        guard_settings_provider: Any | None = None,
    ):
        self.repo = repo
        self.credentials = credentials
        self.event_bus = event_bus
        self.conversations = conversations
        self.memory = memory or MemoryService(memory_dir() / "memory.db", project_id="default")
        self.memory_context_provider = memory_context_provider
        self.memory_authorized_provider = memory_authorized_provider
        self.memory_record_provider = memory_record_provider
        self.usage_record_provider = usage_record_provider
        self.guard_settings_provider = guard_settings_provider
        self.budget = TaskBudgetService(repo)
        from agent_workbench.runtime.budget_accounts import BudgetManager
        from agent_workbench.runtime.progress import ProgressEvaluator
        self.budget_accounts = BudgetManager(repo)
        self.progress = ProgressEvaluator(repo)
        from agent_workbench.runtime.policy_engine import PolicyDecisionEngine
        from agent_workbench.runtime.supervisor_integration import SupervisorIntegration
        self.policy_engine = PolicyDecisionEngine()
        self.supervisor = SupervisorIntegration(
            repo, self.budget_accounts, self.progress, self.policy_engine,
        )
        self._init_observability(max_concurrent_inference)
        from agent_workbench.runtime.context_manager import ContextManager
        self.context_manager = ContextManager(
            repo, event_bus=event_bus, metrics=self.metrics,
        )
        self.deleting_sessions = {
            row["session_id"] for row in repo.db.query(
                "SELECT session_id FROM session_deletions WHERE completed_at IS NULL"
            )
        }
        self.workers: dict[str, SessionWorker] = {}
        self.bus = DurableMessageBus(repo, event_bus)
        self.bus.set_wake(self._wake)
        self.signals = CollaborationSignalHub(repo, event_bus)
        self.subscriptions = SubscriptionRuntime(repo, event_bus, wake=self._wake_subscription)
        self._init_task_planning()
        self.index_builder = IndexBuildCoordinator(event_bus)
        self._started = False

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        interrupted = self.repo.turns.mark_interrupted()
        uncertain_tools = self.repo.turns.mark_running_tools_uncertain()
        uncertain_effects = self.repo.external_effects.mark_running_uncertain()
        uncertain = self.bus.recover_startup()
        uncertain_inbox = self.repo.inbox.recover_startup()
        if uncertain_inbox:
            self.event_bus.emit(
                "subscription", None, status="recovered_uncertain", count=uncertain_inbox,
            )
        if interrupted or uncertain_tools or uncertain_effects:
            self.event_bus.emit(
                "runtime", None, status="recovered_interrupted",
                interrupted_turns=interrupted, uncertain_tools=uncertain_tools,
                uncertain_effects=uncertain_effects,
            )
        if uncertain:
            self.event_bus.emit("delivery", None, status="recovered_uncertain", count=uncertain)
        self.mark_tasks_recovery_required()
        # A08：认领后未发布的事件退回 pending，重启后重发（不会重复执行模型）。
        requeued = self.repo.outbox.requeue_publishing()
        if requeued:
            self.event_bus.emit("runtime", None, status="outbox_requeued", count=requeued)
        self.signals.start()
        self.subscriptions.start()
        # 回放宕机期间生产的持久事件；订阅游标随 inbox 写事务推进，不重放已处理事件。
        for sub in self.repo.subscriptions.list(enabled_only=True):
            self.subscriptions.backfill(sub.id)
        await self.scan_pending()
        # G4：active 群组进程中断后重建下一棒（幂等键在 causation_id）。
        try:
            recovered_groups = await self.recover_active_groups()
            if recovered_groups:
                self.event_bus.emit(
                    "runtime", None, status="groups_recovered",
                    group_ids=recovered_groups,
                )
        except Exception as exc:  # noqa: BLE001
            self.event_bus.emit("error", None, message=f"群组恢复失败：{redact(str(exc))}")
        try:
            recovered_outbox = await self.planning.dispatch_pending_outbox(limit=100)
            if recovered_outbox.get("sent") or recovered_outbox.get("retry") or recovered_outbox.get("dead"):
                self.event_bus.emit(
                    "runtime", None, status="stage_outbox_recovered", **recovered_outbox,
                )
        except Exception as exc:  # noqa: BLE001
            self.event_bus.emit("error", None, message=f"阶段 Outbox 恢复失败：{redact(str(exc))}")
        self._watchdog_task = asyncio.create_task(self._watchdog_loop(), name="runtime-idle-watchdog")

    def ensure_worker(self, session_id: str) -> SessionWorker:
        # worker 导入 Pydantic AI + harness，惰性加载。
        from agent_workbench.runtime.session_worker import SessionWorker

        session = self.repo.sessions.get(session_id)
        if session_id in self.deleting_sessions or session is None:
            raise ValueError("会话正在删除或已删除")
        worker = self.workers.get(session_id)
        if worker is None:
            worker = SessionWorker(
                session_id,
                repo=self.repo,
                bus=self.bus,
                event_bus=self.event_bus,
                conversations=self.conversations,
                credentials=self.credentials,
                manager=self,
                inference_semaphore=self.semaphore,
                memory=self.memory,
                memory_context_provider=self.memory_context_provider,
                memory_authorized_provider=self.memory_authorized_provider,
                memory_record_provider=self.memory_record_provider,
                usage_record_provider=self.usage_record_provider,
                guard_settings_provider=self.guard_settings_provider,
            )
            self.workers[session_id] = worker
            worker.start()
        if session.workspace_path:
            try:
                self.index_builder.schedule(session.workspace_path, session_id)
            except Exception:  # noqa: BLE001
                pass
        return worker

    async def _wake(self, session_id: str) -> None:
        if session_id in self.deleting_sessions or self.repo.sessions.get(session_id) is None:
            return
        self.ensure_worker(session_id).wake_delivery()

    def _wake_subscription(self, session_id: str, inbox_ids: list[str]) -> None:
        if session_id in self.deleting_sessions or self.repo.sessions.get(session_id) is None:
            return
        self.ensure_worker(session_id).enqueue_subscription(inbox_ids)

    def subscriptions_for_session(self, session_id: str) -> list[dict[str, Any]]:
        return [
            {
                "id": sub.id,
                "subscriber_session_id": sub.subscriber_session_id,
                "collaboration_id": sub.collaboration_id,
                "source_session_ids": list(sub.source_session_ids),
                "event_kinds": list(sub.event_kinds),
                "filter": dict(sub.filter),
                "trigger_mode": sub.trigger_mode,
                "enabled": sub.enabled,
                "cursor_seq": sub.cursor_seq,
                "priority": sub.priority,
                "max_events_per_wake": sub.max_events_per_wake,
                "max_chain_depth": sub.max_chain_depth,
            }
            for sub in self.repo.subscriptions.list(subscriber_session_id=session_id)
        ]

    def submit_user_message(self, session_id: str, text: str, canvas_refs: list[dict] | None = None) -> None:
        session = self.repo.sessions.get(session_id)
        if session is None:
            raise KeyError("会话不存在")
        if session.archived:
            raise ValueError("会话已归档")
        if not text.strip():
            raise ValueError("消息不能为空")
        self.ensure_worker(session_id).enqueue_user(text, canvas_refs=canvas_refs)

    def stop_session(self, session_id: str) -> bool:
        worker = self.workers.get(session_id)
        return bool(worker and worker.stop_current())

    def pending_count(self, session_id: str) -> int:
        worker = self.workers.get(session_id)
        queued = worker.pending_count if worker else 0
        return queued + self.repo.deliveries.pending_count(session_id) + self.repo.inbox.pending_count(session_id)

    async def on_turn_completed(self, worker: SessionWorker, turn: Turn, output: str, result: Any) -> None:
        if turn.task_id:
            report = self.check_task_budget(turn.task_id, stop_workers=False)
            if report is not None and report.blocked:
                return
        group = self._group_for_collaboration(turn.collaboration_id)
        if group is None and not turn.collaboration_id:
            group = self._group_for_member_session(turn.session_id)
        if group is not None:
            # 群组接力：只有确认完成的轮次才触发，失败/取消/中断不接力。
            await self._advance_group_relay(group, turn, output)
            return
        if not turn.collaboration_id:
            return
        collab = self.repo.collaborations.get(turn.collaboration_id)
        if collab is None or collab.status != CollaborationStatus.RUNNING.value:
            return
        if collab.mode != CollaborationMode.RELAY.value:
            return
        if collab.direction == CollaborationDirection.ONE_WAY.value and turn.session_id != collab.initiator_session_id:
            return
        targets = self.repo.collab_edges.targets(collab.id, turn.session_id)
        if not targets and not self.repo.collab_edges.list(collab.id):
            # Backward compatibility only for collaborations created before the graph migration.
            # An explicit graph with no outgoing edge for this session is terminal for it.
            fallback = (
                collab.partner_session_id
                if turn.session_id == collab.initiator_session_id
                else collab.initiator_session_id
            )
            targets = [fallback]
        if not output.strip():
            return
        for target in targets:
            if target == turn.session_id or target in self.deleting_sessions or turn.session_id in self.deleting_sessions:
                continue
            delivery, reason = await self.bus.enqueue(
                collaboration_id=collab.id,
                sender_session_id=turn.session_id,
                recipient_session_id=target,
                body=output,
                source_turn_id=turn.id,
                causation_id=turn.id,
                task_id=turn.task_id,
                chain_depth=turn.chain_depth + 1,
                trace_id=turn.trace_id or turn.id,
                correlation_id=turn.correlation_id or turn.trace_id or turn.id,
            )
            if delivery is None:
                self.event_bus.emit(
                    "collaboration", collab.id, status="delivery_skipped",
                    reason=reason, collaboration_id=collab.id, target_session_id=target,
                )
                if reason == "达到最大投递轮数":
                    self.signals.close(collab.id)
                    if collab.task_id:
                        self.repo.tasks.set_status(collab.task_id, "completed", finished=True)
            elif turn.task_id:
                task = self.repo.tasks.get(turn.task_id)
                if task is not None:
                    progress = dict(task.progress)
                    progress["delivery_count"] = int(progress.get("delivery_count", 0)) + 1
                    self.repo.tasks.update_progress(turn.task_id, progress)

    def mark_tasks_recovery_required(self) -> int:
        """Flag Tasks whose interrupted/uncertain work needs a human decision."""
        flagged = 0
        task_ids = {delivery.task_id for delivery in self.repo.recovery.list_uncertain() if delivery.task_id}
        for row in self.repo.db.query(
            "SELECT DISTINCT task_id FROM turns WHERE status='interrupted' AND task_id IS NOT NULL"
        ):
            task_ids.add(str(row["task_id"]))
        for task_id in task_ids:
            task = self.repo.tasks.get(task_id)
            if task is None or task.status in {"completed", "cancelled"}:
                continue
            progress = dict(task.progress)
            if progress.get("recovery_required") and progress.get("recovery_reason") == "interrupted":
                continue
            progress.update({
                "recovery_required": True,
                "recovery_reason": "interrupted",
                "recovery_flagged_at": utc_now(),
            })
            self.repo.tasks.update_progress(task_id, progress)
            flagged += 1
            self.event_bus.emit(
                "task", task_id, status="recovery_required", reason="interrupted",
                task_id=task_id,
            )
        return flagged

    def check_task_budget(
        self, task_id: str, *, pause: bool = True, stop_workers: bool = True,
        provisional: dict[str, int] | None = None,
    ) -> BudgetReport | None:
        report = self.budget.evaluate(task_id, provisional=provisional)
        if report is None:
            return None
        task = self.repo.tasks.get(task_id)
        if task is None or not report.blocked or task.status in {"completed", "cancelled"}:
            return report
        already_blocked = task.status == "paused" and bool(task.progress.get("budget_blocked"))
        if already_blocked or not pause:
            return report
        self.budget.pause(task, report)
        for collab in self.repo.collaborations.by_task(task_id):
            if collab.status == CollaborationStatus.RUNNING.value:
                self.pause_collaboration(collab.id)
        if stop_workers:
            for session_id in self.repo.tasks.sessions(task_id):
                worker = self.workers.get(session_id)
                if worker and worker.current_turn_id:
                    worker.stop_current()
        self.event_bus.emit(
            "task", task_id, status="budget_exceeded",
            task_id=task_id, report=report.to_dict(), reason=report.reason(),
        )
        return report

    async def resume_task_with_budget(self, task_id: str, *, percent: int = 50) -> Task:
        """Raise the exceeded caps explicitly, then resume the Task.

        This is a one-off user decision recorded in budget_events; it never
        writes a permanent override flag.
        """
        task = self.repo.tasks.get(task_id)
        if task is None:
            raise KeyError("任务不存在")
        report = self.budget.evaluate(task_id)
        if report is None or not report.exceeded:
            raise ValueError("该任务当前没有超限预算需要追加")
        budget = raise_budget_limits(task, report, percent)
        return await self._resume_after_budget_action(
            task, report, budget,
            action="limit_raised",
            note=f"用户追加 {percent}% 预算",
            event_status="budget_extended",
        )

    async def resume_task_without_budget(self, task_id: str) -> Task:
        """Remove this Task's budget caps explicitly, then resume it."""
        task = self.repo.tasks.get(task_id)
        if task is None:
            raise KeyError("任务不存在")
        report = self.budget.evaluate(task_id)
        budget = clear_budget_limits(task)
        return await self._resume_after_budget_action(
            task, report, budget,
            action="limits_removed",
            note="用户解除该任务预算限制",
            event_status="budget_limits_removed",
        )

    async def _resume_after_budget_action(
        self,
        task: Task,
        report: BudgetReport | None,
        budget: dict[str, Any],
        *,
        action: str,
        note: str,
        event_status: str,
    ) -> Task:
        task_id = task.id
        progress = dict(task.progress)
        for key in (
            "budget_blocked", "budget_blocked_at", "budget_block_reason",
            "budget_override", "budget_override_at", "budget_override_note",
            "control_status", "control_reason", "control_checkpoint",
        ):
            progress.pop(key, None)
        progress["recovery_required"] = False
        progress["recovery_reason"] = None
        progress["last_budget_action"] = action
        progress["last_budget_action_at"] = utc_now()
        self.repo.tasks.update_budget(task_id, budget)
        updated = self.repo.tasks.set_status(task_id, "running", progress=progress) or task
        for collab in self.repo.collaborations.by_task(task_id):
            if collab.status == CollaborationStatus.PAUSED.value:
                await self.resume_collaboration(collab.id)
        if report is not None:
            self.budget.record(task_id, report, action, note)
        self.event_bus.emit(
            "task", task_id, status=event_status, task_id=task_id,
            note=note, budget=budget,
        )
        return updated

    async def shutdown(self, drain_timeout: float = 30.0) -> None:
        """Graceful drain：停接新任务，在途轮次 drain 宽限内跑完，再关资源池。"""
        self._persist_metrics_snapshot()
        self._started = False
        self.subscriptions.stop()
        self.signals.stop()
        if self._watchdog_task is not None:
            self._watchdog_task.cancel()
            try:
                await self._watchdog_task
            except (asyncio.CancelledError, Exception):
                pass
            self._watchdog_task = None
        for worker in list(self.workers.values()):
            await worker.shutdown(drain_timeout=drain_timeout)
        self.workers.clear()
        try:
            await self.index_builder.close()
        except Exception as exc:  # noqa: BLE001
            logger.error("shutdown: index_builder.close 失败: %s", redact(str(exc)))
        # Codex app-server processes outlive individual turns; close them here
        # so quitting the app never leaves a 400MB child behind.
        try:
            from agent_workbench.adapters.codex_app_server import POOL

            await POOL.close_all()
        except Exception as exc:  # noqa: BLE001
            logger.error("shutdown: Codex app-server POOL.close_all 失败: %s", redact(str(exc)))
        # Web sessions keep a Chromium per account; close them so quitting does
        # not leave headless browsers behind.
        try:
            from agent_workbench.adapters.web_agent import POOL as WEB_POOL

            await WEB_POOL.close_all()
        except Exception as exc:  # noqa: BLE001
            logger.error("shutdown: Web POOL.close_all 失败: %s", redact(str(exc)))
        # Index handles live for the process; release them so a restart or an
        # in-process test run leaves no locked WAL behind.
        try:
            from agent_workbench.tools.file_index import close_all as close_indexes

            close_indexes()
        except Exception as exc:  # noqa: BLE001
            logger.error("shutdown: file_index.close_all 失败: %s", redact(str(exc)))
