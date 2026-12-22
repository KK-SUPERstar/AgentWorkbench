"""Regression coverage for the 2026-12-22 wiring audit findings."""
from __future__ import annotations

import pytest

from agent_workbench.application.service import AppService
from agent_workbench.domain.entities import ModelConfig
from agent_workbench.runtime.conversation import ConversationManager
from agent_workbench.runtime.events import EventBus
from agent_workbench.runtime.guard import GuardConfig
from agent_workbench.runtime.manager import RuntimeManager
from agent_workbench.runtime.memory import MemoryService
from agent_workbench.security.credentials import CredentialStore
from agent_workbench.storage.database import Database
from agent_workbench.storage.migrations import apply_migrations
from agent_workbench.storage.repositories import Repository


@pytest.fixture()
def stack(tmp_path):
    db = Database(tmp_path / "audit.db")
    apply_migrations(db)
    repo = Repository(db)
    bus = EventBus()
    bus.set_journal(repo.events)
    runtime = RuntimeManager(
        repo=repo,
        credentials=CredentialStore(repo.secrets),
        event_bus=bus,
        conversations=ConversationManager(tmp_path / "conversations.db"),
        memory=MemoryService(tmp_path / "memory.db", project_id="test"),
    )
    service = AppService(
        repo=repo,
        credentials=CredentialStore(repo.secrets),
        conversations=ConversationManager(tmp_path / "conversations.db"),
        event_bus=bus,
        runtime=runtime,
    )
    model = repo.models.create(ModelConfig(
        id="m1", display_name="Test", provider="deepseek",
        base_url="https://api.deepseek.com", model_id="deepseek-v4-pro",
    ))
    return service, runtime, model


@pytest.mark.asyncio
async def test_budget_approval_is_task_scoped_single_use_and_validated(stack):
    service, runtime, _model = stack
    try:
        task = service.create_task(title="预算任务")
        other = service.create_task(title="其他任务")
        bm = service.runtime.budget_accounts
        bm.ensure_account(task.id, {"tool_calls": 10})
        bm.ensure_account(other.id, {"tool_calls": 10})
        grant = bm.request_grant(task.id, {"tool_calls": 50}, reason="停滞申请", evidence_refs=["e1"])
        assert grant["reason"] == "停滞申请"

        with pytest.raises(KeyError):
            service.decide_budget_request(other.id, grant["id"], "approve", "错任务",
                                          approved={"tool_calls": 50})
        assert bm.snapshot(task.id)["dimensions"]["tool_calls"]["hard_cap"] == 10

        decided = service.decide_budget_request(
            task.id, grant["id"], "approve", "批准", approved={"tool_calls": 50},
        )
        assert decided["decision"] == "approve"
        assert bm.snapshot(task.id)["dimensions"]["tool_calls"]["hard_cap"] == 60

        with pytest.raises(ValueError):
            service.decide_budget_request(
                task.id, grant["id"], "approve", "重复", approved={"tool_calls": 50},
            )
        with pytest.raises(ValueError):
            service.decide_budget_request(task.id, grant["id"], "reject", "迟到的拒绝")
        assert bm.snapshot(task.id)["dimensions"]["tool_calls"]["hard_cap"] == 60

        pending = bm.request_grant(task.id, {"tool_calls": 5}, evidence_refs=[])
        with pytest.raises(ValueError):
            service.decide_budget_request(
                task.id, pending["id"], "approve", "非法",
                approved={"tool_calls": 5, "bogus": 1},
            )
        assert bm.repo.budget.get_grant(pending["id"])["decision"] == "pending"
        assert bm.snapshot(task.id)["dimensions"]["tool_calls"]["hard_cap"] == 60
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_guard_settings_reject_zero_non_integer_and_unknown(stack):
    service, runtime, _model = stack
    try:
        before = service.harness_guard_settings()
        with pytest.raises(ValueError):
            service.update_harness_guard_settings(repeat_tool_threshold=0)
        with pytest.raises(ValueError):
            service.update_harness_guard_settings(repeat_window=0)
        with pytest.raises(ValueError):
            service.update_harness_guard_settings(repeat_tool_threshold="3")
        with pytest.raises(ValueError):
            service.update_harness_guard_settings(max_steps=10)
        with pytest.raises(ValueError):
            service.harness_settings_set("guard", "policy", {"repeat_tool_threshold": 0})
        after = service.harness_guard_settings()
        assert after["repeat_tool_threshold"] == before["repeat_tool_threshold"]
        assert after["repeat_window"] == before["repeat_window"]

        updated = service.update_harness_guard_settings(
            repeat_tool_threshold=2, repeat_window=5,
        )
        assert updated["repeat_tool_threshold"] == 2
        assert updated["repeat_window"] == 5
    finally:
        await runtime.shutdown()


def test_guard_runtime_clamps_legacy_zero_threshold():
    cfg = GuardConfig.from_settings({"repeat_tool_threshold": 0, "repeat_window": 0})
    assert cfg.repeat_tool_threshold == 1
    assert cfg.repeat_window == 1
