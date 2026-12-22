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

    def create_budget_request(
        self, task_id: str, requested: dict[str, float], reason: str = "",
        evidence_refs: list[str] | None = None,
    ) -> dict:
        """Supervisor 提交预算申请（不自批；决策由 PolicyDecisionEngine）。"""
        return self.runtime.supervisor.request_budget(
            task_id, requested, reason=reason, evidence_refs=evidence_refs,
        )

    def list_budget_requests(self, task_id: str, limit: int = 20):
        return self.repo.harness.budget_requests(task_id, limit)

    def decide_budget_request(
        self, task_id: str, request_id: str, decision: str, reason: str,
        approved: dict | None = None,
    ) -> dict:
        """人工/控制器审批（权限与 Supervisor 自动申请区分：actor=user）。"""
        task = self.get_task(task_id)
        if task is None:
            raise KeyError("任务不存在")
        existing = self.repo.budget.get_grant(request_id)
        if existing is None or existing.get("task_id") != task_id:
            raise KeyError("预算申请不存在")
        if existing.get("decision") != "pending":
            raise ValueError("预算申请已处理，不能重复审批")
        approved_budget = dict(approved or {})
        if decision == "approve" and not approved_budget and existing is not None:
            approved_budget = dict(existing.get("requested_budget") or {})
        try:
            grant = self.runtime.budget_accounts.decide_grant(
                request_id, decision, approved_budget, reason,
            )
        except ValueError:
            raise
        if grant is None:
            raise ValueError("预算申请已处理，不能重复审批")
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

    # ---- 双层任务规划 + 事件级阶段同步（ContextManager 同级的 Runtime 服务）----
    @property
    def _planning(self):
        planning = getattr(self.runtime, "planning", None)
        if planning is None:
            from agent_workbench.runtime.task_planning import TaskPlanningService

            planning = TaskPlanningService(self.repo, event_bus=self.event_bus)
            from agent_workbench.runtime.push_gate import PushGateService

            push_gate = PushGateService(self.repo, planning=planning, event_bus=self.event_bus)
            planning.push_gate = push_gate
            self.runtime.push_gate = push_gate
            self.runtime.planning = planning
        return planning

    @property
    def _push_gate(self):
        self._planning
        push_gate = getattr(self.runtime, "push_gate", None)
        if push_gate is None:
            from agent_workbench.runtime.push_gate import PushGateService

            push_gate = PushGateService(self.repo, planning=self._planning, event_bus=self.event_bus)
            self._planning.push_gate = push_gate
            self.runtime.push_gate = push_gate
        return push_gate

    def get_task_repo(self, task_id: str) -> dict[str, Any]:
        return self._push_gate.inspect(task_id)

    def set_task_repo(self, task_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        required = payload.get("repo_required")
        result = self._push_gate.set_mapping(
            task_id,
            repo_root=payload.get("repo_root"),
            repo_required=bool(required) if required is not None else False,
            push_remote=str(payload.get("push_remote") or "origin"),
            push_branch=payload.get("push_branch"),
            auto_push_on_pass=bool(payload.get("auto_push_on_pass", False)),
        )
        return {**result, "push_gate": self._push_gate.inspect(task_id)}

    async def push_task(self, task_id: str) -> dict[str, Any]:
        return await self._push_gate.push(task_id, auto=False)

    async def revert_task_push(self, task_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._push_gate.revert(
            task_id, str(payload.get("commit") or ""), reason=str(payload.get("reason") or ""),
        )

    def task_plan(self, task_id: str) -> dict[str, Any]:
        return self._planning.get_task_plan(task_id)

    def set_task_baseline(self, task_id: str, payload: dict[str, Any], actor: str = "user") -> dict[str, Any]:
        return self._planning.set_baseline(
            task_id, payload.get("items") or [], actor=actor,
            locked=bool(payload.get("locked", False)),
        )

    def lock_task_baseline(self, task_id: str, *, locked: bool, item_id: str | None = None, actor: str = "user") -> dict[str, Any]:
        return self._planning.lock_baseline(task_id, locked, item_id=item_id, actor=actor)

    def decide_task_plan_proposal(self, task_id: str, item_id: str, *, decision: str, reason: str = "", actor: str = "user") -> dict[str, Any]:
        return self._planning.decide_plan_proposal(task_id, item_id, decision=decision, actor=actor, reason=reason)

    def decide_task_baseline(
        self, task_id: str, *, decision: str, reason: str = "", actor: str = "user",
        actor_session_id: str | None = None,
    ) -> dict[str, Any]:
        return self._planning.decide_agent_baseline(
            task_id, decision=decision, reason=reason, actor=actor, actor_session_id=actor_session_id,
        )

    def set_task_plan_settings(self, task_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        allowed = ("auto_approve_agent_plan", "approval_policy", "approver_session_id", "requires_human_approval")
        if not any(key in payload for key in allowed):
            raise ValueError("缺少审批策略设置（approval_policy / approver_session_id / requires_human_approval）")
        return self._planning.set_plan_settings(
            task_id,
            auto_approve_agent_plan=(
                bool(payload.get("auto_approve_agent_plan"))
                if "auto_approve_agent_plan" in payload else None
            ),
            approval_policy=payload.get("approval_policy") if "approval_policy" in payload else None,
            approver_session_id=(
                str(payload.get("approver_session_id") or "")
                if "approver_session_id" in payload else None
            ),
            requires_human_approval=(
                payload.get("requires_human_approval")
                if "requires_human_approval" in payload else None
            ),
        )

    def task_stage_sync(self, task_id: str) -> dict[str, Any]:
        return self._planning.get_stage_sync(task_id)

    async def set_task_stages(self, task_id: str, payload: dict[str, Any], actor: str = "user") -> dict[str, Any]:
        if payload.get("from_baseline"):
            return await self._planning.plan_stages_from_baseline(
                task_id,
                producer_session_id=payload.get("producer_session_id"),
                reviewer_session_id=payload.get("reviewer_session_id"),
                verifier_session_id=payload.get("verifier_session_id"),
                max_rework=int(payload.get("max_rework", 2)),
                max_reject=int(payload.get("max_reject", 1)),
                no_diff_plan_item_ids=list(payload.get("no_diff_plan_item_ids") or []),
                actor=actor,
            )
        return await self._planning.plan_stages(task_id, payload.get("stages") or [], actor=actor)

    async def submit_task_artifact(self, task_id: str, stage_id: str, payload: dict[str, Any], actor_session_id: str | None = None, actor_source: str = "human") -> dict[str, Any]:
        return await self._planning.submit_artifact_async(
            task_id, stage_id,
            ref=str(payload.get("ref") or ""), summary=str(payload.get("summary") or ""),
            commit_sha=str(payload.get("commit_sha") or "").strip() or None,
            intent_ref=str(payload.get("intent_ref") or "").strip() or None,
            changed_paths=payload.get("changed_paths") or [],
            revision=payload.get("revision"),
            expected_revision=payload.get("expected_revision"),
            expected_stream_version=payload.get("expected_stream_version"),
            actor_session_id=actor_session_id, actor_source=actor_source,
            request_review=bool(payload.get("request_review", True)),
        )

    async def decide_task_stage(self, task_id: str, stage_id: str, payload: dict[str, Any], actor_session_id: str | None = None) -> dict[str, Any]:
        feedback = payload.get("feedback")
        if feedback is None:
            feedback = {
                "reason": str(payload.get("reason") or ""),
                "failed_criteria": payload.get("failed_criteria") or [],
                "expected_change": str(payload.get("expected_change") or ""),
            }
        return await self._planning.decide_review_async(
            task_id, stage_id, int(payload.get("revision", 0)),
            str(payload.get("decision") or ""),
            feedback=feedback,
            rollback_to_stage_id=payload.get("rollback_to_stage_id"),
            replan=bool(payload.get("replan", False)),
            gate_role=payload.get("gate_role"),
            actor_session_id=actor_session_id, actor_source="human",
            expected_stream_version=payload.get("expected_stream_version"),
        )

    async def resume_task_stage(self, task_id: str, stage_id: str, *, actor: str = "user", reason: str = "human_resume") -> dict[str, Any]:
        return await self._planning.resume_stage(task_id, stage_id, actor=actor, reason=reason)
