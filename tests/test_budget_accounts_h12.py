"""H1.2：预算账户账本 + 进展评估。

BudgetManager：多维账户、原子预留（并发不超额）、结算、申请审批。
ProgressEvaluator：证据化进展（工具结果 + 工作区变化）。
"""
from __future__ import annotations

import asyncio

import pytest

from agent_workbench.runtime.budget_accounts import BudgetManager
from agent_workbench.runtime.progress import ProgressEvaluator
from agent_workbench.security.credentials import CredentialStore
from agent_workbench.storage.database import Database
from agent_workbench.storage.migrations import MIGRATIONS, apply_migrations
from agent_workbench.storage.repositories import Repository


@pytest.fixture()
def repo(tmp_path):
    db = Database(tmp_path / "t.db")
    apply_migrations(db)
    return Repository(db)


@pytest.fixture()
def manager(repo):
    from agent_workbench.runtime.events import EventBus
    from agent_workbench.runtime.manager import RuntimeManager

    bus = EventBus()
    runtime = RuntimeManager(
        repo=repo,
        credentials=CredentialStore(repo.secrets),
        event_bus=bus,
        conversations=None,
        memory=None,
    )
    return runtime


def test_migration_17_tables(repo):
    assert any(version == 17 for version, _ in MIGRATIONS)
    for table in ("harness_budget_accounts", "harness_budget_events", "harness_budget_grants"):
        row = repo.db.query_one(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)
        )
        assert row is not None


def test_account_reserve_settle_and_snapshot(repo):
    bm = BudgetManager(repo)
    assert bm.ensure_account("task_1", {"tool_calls": 100})["scope_id"] == "task_1"
    assert bm.reserve("task_1", "tool_calls", 85) is True
    assert bm.reserve("task_1", "tool_calls", 16) is False, "超出 hard_cap 必须拒绝"
    snap = bm.snapshot("task_1")
    assert snap["budget_status"] == "warning"
    dim = snap["dimensions"]["tool_calls"]
    assert dim["consumed"] == 0 and dim["reserved"] == 85
    assert dim["available"] == 15
    assert bm.settle("task_1", "tool_calls", 85)
    snap = bm.snapshot("task_1")
    assert snap["dimensions"]["tool_calls"]["consumed"] == 85
    assert snap["budget_status"] == "warning", "结算后 85/100 仍在 warning 区间"
    # 满额账户：reserve 到 cap → exhausted。
    assert bm.ensure_account("task_1b", {"tool_calls": 90})["scope_id"] == "task_1b"
    assert bm.reserve("task_1b", "tool_calls", 90) is True
    assert bm.snapshot("task_1b")["budget_status"] == "exhausted"


def test_concurrent_reservation_never_overdraws(repo):
    """并发预留同一账户：总预留不得超过硬上限（原子事务）。"""
    bm = BudgetManager(repo)
    bm.ensure_account("task_c", {"tool_calls": 100})

    async def one() -> bool:
        return bm.reserve("task_c", "tool_calls", 60)

    async def race() -> int:
        results = await asyncio.gather(*[one() for _ in range(4)])
        return sum(1 for ok in results if ok)

    approved = asyncio.run(race())
    assert approved == 1, "100 上限下 4 个 60 预留只应有一个成功"
    snap = bm.snapshot("task_c")
    assert snap["dimensions"]["tool_calls"]["reserved"] == 60


def test_grant_approval_extends_account(repo):
    bm = BudgetManager(repo)
    bm.ensure_account("task_g", {"tool_calls": 10})
    grant = bm.request_grant("task_g", {"tool_calls": 50}, evidence_refs=["tool_calls:41"])
    assert grant["decision"] == "pending"
    decided = bm.decide_grant(grant["id"], "approve", {"tool_calls": 50}, "证据充分")
    assert decided["decision"] == "approve"
    assert bm.snapshot("task_g")["dimensions"]["tool_calls"]["hard_cap"] == 60
    # 拒绝不扩容。
    grant2 = bm.request_grant("task_g", {"tool_calls": 999}, evidence_refs=[])
    bm.decide_grant(grant2["id"], "reject", {}, "超出硬上限")
    assert bm.snapshot("task_g")["dimensions"]["tool_calls"]["hard_cap"] == 60


def test_duplicate_approval_invalid_budget_and_late_decisions(repo):
    bm = BudgetManager(repo)
    bm.ensure_account("task_safe", {"tool_calls": 10})
    grant = bm.request_grant("task_safe", {"tool_calls": 50}, evidence_refs=["e1"], reason="需要扩容")
    assert grant["reason"] == "需要扩容"
    first = bm.decide_grant(grant["id"], "approve", {"tool_calls": 50}, "批准")
    assert first["decision"] == "approve"
    assert bm.snapshot("task_safe")["dimensions"]["tool_calls"]["hard_cap"] == 60

    # 同一申请再次批准/拒绝都不能二次扩容或改写已批结果。
    assert bm.decide_grant(grant["id"], "approve", {"tool_calls": 50}, "重复审批") is None
    assert bm.decide_grant(grant["id"], "reject", {}, "迟到的拒绝") is None
    assert bm.snapshot("task_safe")["dimensions"]["tool_calls"]["hard_cap"] == 60
    assert bm.repo.budget.get_grant(grant["id"])["decision"] == "approve"

    grant2 = bm.request_grant("task_safe", {"tool_calls": 5}, evidence_refs=[])
    for bad in (
        {},
        {"tool_calls": -999},
        {"tool_calls": 0},
        {"tool_calls": float("nan")},
        {"tool_calls": float("inf")},
        {"tool_calls": True},
        {"tool_calls": "10"},
        {"tool_calls": 10, "bogus": 7},
    ):
        with pytest.raises(ValueError):
            bm.decide_grant(grant2["id"], "approve", bad, "非法预算")
    assert bm.repo.budget.get_grant(grant2["id"])["decision"] == "pending"
    assert bm.snapshot("task_safe")["dimensions"]["tool_calls"]["hard_cap"] == 60

    rejected = bm.decide_grant(grant2["id"], "reject", {}, "拒绝")
    assert rejected["decision"] == "reject"
    assert bm.decide_grant(grant2["id"], "approve", {"tool_calls": 5}, "拒绝后改批") is None
    assert bm.snapshot("task_safe")["dimensions"]["tool_calls"]["hard_cap"] == 60


def test_progress_advancing_on_workspace_change(repo):
    pe = ProgressEvaluator(repo)
    result = pe.assess("task_p", workspace_before="abc123", workspace_after="def456")
    assert result["status"] == "advancing"
    assert result["evidence"]["workspace_changed"] is True


def test_progress_regressing_on_test_failures(repo):
    from agent_workbench.domain.entities import ModelConfig, Session, Turn

    pe = ProgressEvaluator(repo)
    repo.models.create(ModelConfig(
        id="m", display_name="m", provider="openai",
        base_url="http://127.0.0.1:1/v1", model_id="local",
    ))
    repo.sessions.create(Session(
        id="s", name="n", model_config_id="m", workspace_path=None,
        system_prompt="", permissions={}, model_snapshot={},
    ))
    repo.turns.create(turn_id="t", session_id="s", trigger="user", task_id="task_r")
    repo.tool_calls.start(
        tool_call_id="tc1", session_id="s", turn_id="t", call_id="c1",
        tool_name="run_command", args={}, task_id="task_r",
    )
    repo.tool_calls.finish(
        session_id="s", call_id="c1", status="success",
        result_text="3 failed tests 测试失败",
    )
    repo.tool_calls.start(
        tool_call_id="tc2", session_id="s", turn_id="t", call_id="c2",
        tool_name="run_command", args={}, task_id="task_r",
    )
    repo.tool_calls.finish(
        session_id="s", call_id="c2", status="success",
        result_text="2 failed tests 测试失败",
    )
    result = pe.assess("task_r")
    assert result["status"] == "regressing"
    assert result["evidence"]["test_failures"] == 2
