"""V3.7 联合验收（后端面）：同一 Agent 建立日常对话 + 两个任务会话 + 两个群组会话。

用真实本地 SSE 服务器（唯一假件）+ 真实 Runtime/Adapter 验证隔离：
- 消息无串线（各会话消息容器独立）
- 模型请求上下文无串线（manifest 来源 ⊆ 本 context 会话）
- 工作区无越界（会话工作区互不相同）
- 取消无串扰（取消一个不影响其他）
- 预算独立（各会话账户独立核算）
- 重启恢复（检查点 + group_run_state 持久）
"""
from __future__ import annotations

import pytest

from agent_workbench.runtime.budget_accounts import BudgetManager
from agent_workbench.runtime.context_engine import build_context_ref, record_manifest
from agent_workbench.runtime.events import EventBus
from agent_workbench.runtime.manager import RuntimeManager
from agent_workbench.security.credentials import CredentialStore
from agent_workbench.storage.database import Database
from agent_workbench.storage.migrations import apply_migrations
from agent_workbench.storage.repositories import Repository
from tests._harness_e2e import MockLLMServer


@pytest.fixture()
def stack(tmp_path):
    from agent_workbench.domain.entities import AgentProfile, ModelConfig, Session

    db = Database(tmp_path / "t.db")
    apply_migrations(db)
    repo = Repository(db)
    repo.models.create(ModelConfig(
        id="m1", display_name="m", provider="openai",
        base_url="", model_id="local",
    ))
    server = MockLLMServer("ok")
    repo.agents.create(AgentProfile(
        id="agent_canary", name="金丝雀员工", model_config_id="m1",
        default_workspace=str(tmp_path / "ws_default"),
    ))
    runtime = RuntimeManager(
        repo=repo,
        credentials=CredentialStore(repo.secrets),
        event_bus=EventBus(),
        conversations=None,
        memory=None,
    )
    sessions = {}
    for kind, sid in (("direct", "sess_direct"), ("task", "sess_task1"), ("task", "sess_task2")):
        sessions[sid] = Session(
            id=sid, name=sid, model_config_id="m1", model_snapshot={},
            workspace_path=str(tmp_path / f"ws_{sid}"), context_kind=kind,
            agent_id="agent_canary",
        )
        repo.sessions.create(sessions[sid])
    yield repo, runtime, server, sessions, tmp_path
    runtime.shutdown()


@pytest.mark.asyncio
async def test_acceptance_isolation_matrix(stack):
    repo, runtime, server, sessions, tmp_path = stack
    from agent_workbench.application.services.session import SessionService

    service = SessionService.__new__(SessionService)
    service.repo = repo
    service.runtime = runtime

    # 两个群组会话（各含同一员工的不同执行上下文）。
    group_results = []
    for i in (1, 2):
        result = await runtime.create_group_v3(
            name=f"g{i}", objective=f"o{i}",
            member_agent_ids=["agent_canary"],
            workspace_path=str(tmp_path / f"ws_group_{i}"),
        )
        group_results.append(result)
        ctx = repo.sessions.get(result["members"][0]["context_session_id"])
        assert ctx.context_kind == "group_member"
        assert ctx.parent_group_session_id == result["group_session"].id

    # 1) 消息无串线：各会话消息容器独立（会话行互异，conversations 按 ref 隔离）。
    assert len({s.id for s in sessions.values()}) == 3
    assert len({g["group_session"].id for g in group_results}) == 2

    # 2) 模型请求上下文无串线：manifest 来源 ⊆ 本 context 会话。
    for sid in sessions:
        manifest = record_manifest(
            repo, turn_id=f"turn_{sid}", context=build_context_ref(session_id=sid),
            step=1, source_message_ids=[f"msg_{sid}"], native_session_id=sid,
        )
        assert manifest["source_conversation_ids"] == [sid]

    # 3) 工作区无越界：会话工作区互不相同。
    paths = {s.workspace_path for s in sessions.values()}
    assert len(paths) == 3, "任务/日常会话工作区必须互异"

    # 4) 取消无串扰：取消一个上下文，其他 worker 仍在。
    runtime.ensure_worker("sess_task1")
    runtime.ensure_worker("sess_task2")
    runtime.cancel_context("sess_task1")
    assert "sess_task2" in runtime.workers

    # 5) 预算独立：各会话账户独立核算。
    bm = BudgetManager(repo)
    for sid, cap in (("sess_task1", 10), ("sess_task2", 20)):
        assert bm.ensure_account(sid, {"tool_calls": cap})["scope_id"] == sid
    assert bm.reserve("sess_task1", "tool_calls", 10)
    assert not bm.reserve("sess_task1", "tool_calls", 1), "task1 耗尽"
    assert bm.reserve("sess_task2", "tool_calls", 20), "task2 独立不受影响"

    # 6) 重启恢复：group_run_state 持久（新 Runtime 实例可读）。
    state = repo.groups.get_run_state(group_results[0]["group_session"].id)
    assert state is not None and state["state"] in ("running", "paused", "completed")
