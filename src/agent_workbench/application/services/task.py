"""Task domain: Task rows, membership, budget gates and lifecycle (R2.2 batch 2)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agent_workbench.application.service_base import ServiceBase
from agent_workbench.domain.entities import BudgetEvent, Task, utc_now
from agent_workbench.utils.ids import new_id




class TaskService(ServiceBase):
    """Owns Task CRUD and the pause/resume/cancel gate in front of the runtime."""

    domain = "task"

    def create_task(
        self,
        *,
        title: str,
        goal: str = "",
        owner_session_id: str | None = None,
        session_ids: list[str] | None = None,
        constraints: dict[str, Any] | None = None,
        budget: dict[str, Any] | None = None,
        acceptance: dict[str, Any] | None = None,
        status: str = "draft",
    ) -> Task:
        if not title.strip():
            raise ValueError("任务标题不能为空")
        task = Task(
            id=new_id("task"), title=title.strip()[:200], goal=goal,
            status=status, owner_session_id=owner_session_id,
            constraints=constraints or {}, budget=budget or {},
            acceptance=acceptance or {},
        )
        participants = list(session_ids or [])
        if owner_session_id:
            participants.insert(0, owner_session_id)
        # 参与者必须是真实会话：否则 SQLite 外键错误会以 500 泄漏到 API 层。
        unknown = [sid for sid in dict.fromkeys(participants) if self.repo.sessions.get(sid) is None]
        if unknown:
            raise KeyError(f"会话不存在：{', '.join(unknown)}")
        return self.repo.tasks.create(task, participants)

    def get_task(self, task_id: str) -> Task | None:
        return self.repo.tasks.get(task_id)

    def list_tasks(self, *, status: str | None = None, session_id: str | None = None) -> list[Task]:
        return self.repo.tasks.list(status=status, session_id=session_id)

    def task_sessions(self, task_id: str) -> list[str]:
        return self.repo.tasks.sessions(task_id)

    def task_usage(self, task_id: str) -> dict[str, int]:
        return self.repo.tasks.usage(task_id)

    def task_turns(self, task_id: str):
        return self.repo.tasks.turns(task_id)

    def task_deliveries(self, task_id: str):
        return self.repo.deliveries.list_by_task(task_id)

    def task_budget(self, task_id: str):
        return self.runtime.budget.evaluate(task_id)

    def task_budget_events(self, task_id: str):
        return self.repo.budget.list(task_id)

    # -- Execution Control Plane API（H4） ------------------------------------
    def task_budget_snapshot(self, task_id: str):
        """预算账户 DTO（前端不得自行推算余额）。"""
        return self.runtime.budget_accounts.snapshot(task_id)

    def task_execution_control(self, task_id: str):
        """执行控制状态：控制状态 + 最新检查点 + 可恢复性。"""
        task = self.get_task(task_id)
        if task is None:
            return None
        base = self.repo.harness.execution_control(task)
        base.update({
            "supervisor_status": "available" if self.runtime.supervisor.assess is not None else "unavailable",
            "resumable": task.status == "paused",
            "updated_at": task.updated_at,
        })
        return base

    def task_checkpoints(self, task_id: str, limit: int = 20):
        return self.repo.harness.checkpoints(task_id, limit)

    def create_budget_request(self, task_id: str, requested: dict[str, float], reason: str = "") -> dict:
        """Supervisor 提交预算申请（不自批；决策由 PolicyDecisionEngine）。"""
        return self.runtime.supervisor.request_budget(task_id, requested)

    def list_budget_requests(self, task_id: str, limit: int = 20):
        return self.repo.harness.budget_requests(task_id, limit)

    def decide_budget_request(
        self, task_id: str, request_id: str, decision: str, reason: str,
    ) -> dict:
        """人工/控制器审批（权限与 Supervisor 自动申请区分：actor=user）。"""
        task = self.get_task(task_id)
        if task is None:
            raise KeyError("任务不存在")
        grant = self.runtime.budget_accounts.decide_grant(
            request_id, decision, {}, reason,
        )
        if grant is None:
            raise KeyError("预算申请不存在")
        self.repo.budget.add(
            BudgetEvent(
                id=new_id("bev"), task_id=task_id, kind=f"grant_{decision}",
                limit_value=-1, observed_value=-1, action=decision, note=reason,
            )
        )
        return grant

    def tasks_needing_recovery(self):
        return [
            task for task in self.repo.tasks.list(limit=200)
            if task.progress.get("recovery_required")
            and task.status not in ("completed", "cancelled")
        ]

    def pause_task(self, task_id: str, reason: str = "用户暂停任务") -> Task:
        task = self.repo.tasks.get(task_id)
        if task is None:
            raise KeyError("任务不存在")
        for collab in self.repo.collaborations.by_task(task_id):
            if collab.status == "running":
                self.runtime.pause_collaboration(collab.id)
        return self.repo.tasks.set_status(task_id, "paused", progress={
            **task.progress, "last_pause_reason": reason,
        }) or task

    async def resume_task(
        self,
        task_id: str,
        *,
        budget_action: str | None = None,
        budget_percent: int = 50,
    ) -> Task:
        """Resume a Task.

        A budget-blocked Task requires an explicit user action: ``extend`` to
        raise the caps, ``remove`` to clear this Task's caps, or ``cancel`` to
        end it. There is no implicit permanent bypass.
        """
        task = self.repo.tasks.get(task_id)
        if task is None:
            raise KeyError("任务不存在")
        blocked = bool(task.progress.get("budget_blocked"))
        if blocked and budget_action is None:
            report = self.runtime.budget.evaluate(task_id)
            reason = report.reason() if report is not None else "任务预算已超限"
            raise ValueError(reason + "；请选择追加预算、解除限制或结束任务")
        if budget_action == "extend":
            return await self.runtime.resume_task_with_budget(
                task_id, percent=budget_percent,
            )
        if budget_action == "remove":
            return await self.runtime.resume_task_without_budget(task_id)
        if budget_action == "cancel":
            return self.cancel_task(task_id, "用户因预算超限结束任务")
        if budget_action not in (None, ""):
            raise ValueError(f"未知预算处理动作：{budget_action}")
        for collab in self.repo.collaborations.by_task(task_id):
            if collab.status == "paused":
                await self.runtime.resume_collaboration(collab.id)
        updated = self.repo.tasks.set_status(task_id, "running", progress={
            **{k: v for k, v in task.progress.items() if k not in
               ("control_status", "control_reason", "control_checkpoint", "control_at")},
            "resumed_at": utc_now(),
        }) or task
        event_bus = getattr(self.runtime, "event_bus", None)
        if event_bus is not None:
            event_bus.emit(
                "execution.resumed", task_id,
                task_id=task_id, resume_reason="user_resume",
            )
        return updated

    def finalize_task(self, task_id: str, ops: list[dict[str, Any]]) -> dict[str, Any]:
        """Finalization Lane：任务暂停时执行受限清理（白名单 + 路径约束 + 审计）。

        只允许结构化 delete_paths（删除工作区内临时文件）；任意 run_command
        永不视为安全清理。每条 op 独立审计（harness_guard_events kind=finalization），
        单 op 失败不阻断其余清理。
        """
        task = self.repo.tasks.get(task_id)
        if task is None:
            raise KeyError("任务不存在")
        session = None
        if task.owner_session_id:
            session = self.repo.sessions.get(task.owner_session_id)
        workspace = (session.workspace_path if session else "") or ""
        results: list[dict[str, Any]] = []
        for index, op in enumerate(ops or []):
            if not isinstance(op, dict) or op.get("action") != "delete_paths":
                results.append({"index": index, "ok": False, "error": "只支持 delete_paths"})
                continue
            deleted: list[str] = []
            try:
                for raw in op.get("paths") or []:
                    target = Path(str(raw)).expanduser()
                    if not str(target).startswith(str(Path(workspace).resolve())):
                        raise ValueError("清理路径必须位于任务工作区内")
                    if target.is_file():
                        target.unlink()
                        deleted.append(str(target))
                    elif target.is_dir():
                        raise ValueError("目录清理不在第一版白名单内")
                    else:
                        raise ValueError("路径不存在")
                results.append({"index": index, "ok": True, "deleted": deleted})
            except Exception as exc:  # noqa: BLE001
                results.append({"index": index, "ok": False, "error": str(exc)})
            self.repo.harness.record_guard_event(
                session_id=task.owner_session_id,
                kind="finalization",
                tool_name="delete_paths",
                fingerprint=f"finalization:{task_id}:{index}",
                count=1,
                detail={"op": index, "ok": results[-1]["ok"]},
            )
        return {"task_id": task_id, "results": results}

    def cancel_task(self, task_id: str, reason: str = "用户取消任务") -> Task:
        task = self.repo.tasks.get(task_id)
        if task is None:
            raise KeyError("任务不存在")
        for collab in self.repo.collaborations.by_task(task_id):
            if collab.status in ("running", "paused"):
                self.runtime.stop_collaboration(collab.id, reason)
        return self.repo.tasks.set_status(task_id, "cancelled", finished=True,
                                          progress={**task.progress, "cancel_reason": reason}) or task
