"""BudgetManager：多维预算账户账本（H1.2）。

职责：账户开立、原子预留（并发安全）、结算、申请与审批记录。
复用 BudgetRepository 的 harness_budget_accounts / events / grants。
不取代既有 TaskBudgetService（用量评估仍走它）；账户账本为
Execution Control Plane 的预算主体（Task 归属），前端经 snapshot 消费。
"""
from __future__ import annotations

import math
from typing import Any

from agent_workbench.storage.repositories import Repository

# 默认账户维度与硬上限（可被任务级配置覆盖）。
DEFAULT_DIMENSIONS: dict[str, float] = {
    "tool_calls": 200,
    "input_tokens": 2_000_000,
    "output_tokens": 1_000_000,
    "active_seconds": 86_400,
    "tool_runtime_ms": 3_600_000,
    "retry_count": 20,
    "concurrency": 1,
}


class BudgetManager:
    def __init__(self, repo: Repository):
        self.repo = repo

    def ensure_account(self, task_id: str, hard_cap: dict[str, float] | None = None) -> dict[str, Any]:
        cap = {**DEFAULT_DIMENSIONS, **(hard_cap or {})}
        return self.repo.budget.open_account("task", task_id, cap)

    def reserve(self, task_id: str, dimension: str, amount: float, *, event_idem: str | None = None) -> bool:
        """原子预留：账户不存在先开立；超额返回 False（调用方停接新工作）。"""
        account = self.ensure_account(task_id)
        return self.repo.budget.reserve(
            account["id"], dimension, float(amount), event_idem=event_idem, task_id=task_id,
        )

    def settle(self, task_id: str, dimension: str, amount: float) -> bool:
        account = self.get_account(task_id)
        if account is None:
            return False
        return self.repo.budget.settle(account["id"], dimension, float(amount))

    def get_account(self, task_id: str) -> dict[str, Any] | None:
        return self.repo.budget.get_account("task", task_id)

    def snapshot(self, task_id: str) -> dict[str, Any] | None:
        """API DTO：账户 + 每维可用余额（前端不得自行推算）。"""
        account = self.get_account(task_id)
        if account is None:
            return None
        consumed = account["consumed"]
        reserved = account["reserved"]
        hard_cap = account["hard_cap"]
        dimensions: dict[str, Any] = {}
        for dim, cap in hard_cap.items():
            used = float(consumed.get(dim, 0)) + float(reserved.get(dim, 0))
            dimensions[dim] = {
                "unit": _unit(dim),
                "hard_cap": cap,
                "consumed": float(consumed.get(dim, 0)),
                "reserved": float(reserved.get(dim, 0)),
                "available": max(cap - used, 0.0),
            }
        return {
            "task_id": task_id,
            "budget_status": _status(consumed, reserved, hard_cap),
            "policy_version": account["policy_version"],
            "dimensions": dimensions,
            "initial_grant": account["initial_grant"],
            "extension_grant": account["extension_grant"],
            "hard_cap": hard_cap,
        }

    def request_grant(
        self, task_id: str, requested: dict[str, float],
        evidence_refs: list[str] | None = None, supervisor_run_id: str | None = None,
        reason: str = "",
    ) -> dict[str, Any]:
        return self.repo.budget.create_grant(
            task_id, requested, supervisor_run_id=supervisor_run_id,
            evidence_refs=evidence_refs, reason=reason,
        )

    def decide_grant(
        self, grant_id: str, decision: str, approved: dict[str, float], reason: str,
    ) -> dict[str, Any] | None:
        """Pending-only decision; approval and account extension commit atomically."""
        if decision not in ("approve", "reject"):
            raise ValueError("审批决定必须是 approve / reject")
        approved_clean: dict[str, float] = {}
        if decision == "approve":
            if not isinstance(approved, dict) or not approved:
                raise ValueError("批准预算不能为空")
            for dim, amount in approved.items():
                if not isinstance(dim, str) or not dim.strip():
                    raise ValueError("预算维度名称无效")
                if isinstance(amount, bool) or not isinstance(amount, (int, float)):
                    raise ValueError(f"预算维度 {dim} 的额度必须是有限正数")
                value = float(amount)
                if not math.isfinite(value) or value <= 0:
                    raise ValueError(f"预算维度 {dim} 的额度必须是有限正数")
                approved_clean[dim] = value

        return self.repo.budget.decide_grant_atomic(
            grant_id, decision, approved_clean, reason,
        )


def _unit(dimension: str) -> str:
    return {
        "tool_calls": "count", "input_tokens": "tokens", "output_tokens": "tokens",
        "active_seconds": "seconds", "tool_runtime_ms": "ms",
        "retry_count": "count", "concurrency": "slots",
    }.get(dimension, "count")


def _status(consumed: dict, reserved: dict, hard_cap: dict) -> str:
    for dim, cap in hard_cap.items():
        used = float(consumed.get(dim, 0)) + float(reserved.get(dim, 0))
        if used >= cap:
            return "exhausted"
        if used >= cap * 0.8:
            return "warning"
    return "healthy"


def _now() -> str:
    from agent_workbench.domain.entities import utc_now

    return utc_now()
