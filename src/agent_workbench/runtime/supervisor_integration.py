"""SupervisorIntegration：执行监督的评估与预算申请（H2）。

与 runtime/supervisor.py（SupervisorService：告警/问答）职责分离。
只负责：读任务状态、采进展证据、分析无进展/重复失败、提出预算扩展申请、
提交下一步计划。不得：直接改硬上限、改余额、关 Guard、绕权限、自批申请。

Supervisor 不可用时：保存现场（检查点）并暂停，不默认批准扩容。
Supervisor 自身模型调用成本计入监督资源账本（budget event）。
"""
from __future__ import annotations

from typing import Any

from agent_workbench.domain.entities import utc_now
from agent_workbench.runtime.progress import ProgressEvaluator


class SupervisorUnavailableError(RuntimeError):
    """Supervisor 离线：不得默认批准扩容。"""


class SupervisorIntegration:
    def __init__(
        self,
        repo,
        budget_manager,
        progress: ProgressEvaluator,
        policy_engine,
        assessor=None,
    ):
        self.repo = repo
        self.budget = budget_manager
        self.progress = progress
        self.policy = policy_engine
        # assessor: 真实模型监督调用（H2 阶段可注入）；None = 不可用。
        self.assessor = assessor

    def assess(self, task_id: str, *, workspace_before: str | None = None, workspace_after: str | None = None) -> dict[str, Any]:
        """评估任务进展；Supervisor 不可用时抛 SupervisorUnavailableError。"""
        if self.assessor is None:
            raise SupervisorUnavailableError("Supervisor 不可用：保存现场并暂停，不默认批准扩容")
        progress = self.progress.assess(
            task_id, workspace_before=workspace_before, workspace_after=workspace_after,
        )
        plan = self.assessor(task_id, progress)
        return {**progress, "plan": plan}

    def request_budget(
        self,
        task_id: str,
        requested: dict[str, float],
        *,
        reason: str = "",
        evidence_refs: list[str] | None = None,
        workspace_before: str | None = None,
        workspace_after: str | None = None,
    ) -> dict[str, Any]:
        """进展停滞/回归且有证据 → 提交预算申请（不自批）。

        决策由 PolicyDecisionEngine 审批；Supervisor 只提交申请与证据。
        Supervisor 不可用 → 检查点暂停（调用方处理）。
        """
        progress = self.progress.assess(
            task_id, workspace_before=workspace_before, workspace_after=workspace_after,
        )
        if progress["status"] not in ("stalled", "regressing", "blocked"):
            return {"progress": progress, "grant": None, "decision": None,
                "reason": f"进展 {progress['status']}，无需扩容申请"}
        merged_evidence = [
            f"tool_calls:{progress['evidence']['tool_calls']}",
            f"test_failures:{progress['evidence']['test_failures']}",
        ]
        for ref in evidence_refs or []:
            if isinstance(ref, str) and ref and ref not in merged_evidence:
                merged_evidence.append(ref)
        plan = ""
        if self.assessor is not None:
            try:
                plan = self.assessor(task_id, progress)
                merged_evidence.append(f"plan:{plan}")
            except Exception:  # noqa: BLE001
                plan = ""
        grant = self.budget.request_grant(
            task_id, requested, evidence_refs=merged_evidence, reason=reason,
        )
        account = self.budget.get_account(task_id)
        decision = self.policy.decide(
            task_id=task_id, requested=requested, account=account,
            evidence_refs=merged_evidence,
        )
        # Supervisor 自身评估成本计入监督账本（estimated）。
        self._record_supervisor_cost(task_id)
        return {"progress": progress, "grant": grant, "decision": decision.to_dict(),
                "reason": decision.reason}

    def _record_supervisor_cost(self, task_id: str) -> None:
        account = self.budget.get_account(task_id)
        if account is None:
            return
        self.repo.budget.reserve(
            account["id"], "tool_calls", 1, event_idem=f"supervisor:{task_id}:{utc_now()}",
            task_id=task_id,
        )
