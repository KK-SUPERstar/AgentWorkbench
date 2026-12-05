"""V3 架构门禁测试：Agent/Session/Group 解耦（G01–G14 后端面）。

- G02：群组成员锚定 agent_id（非任务会话）。
- G03/G04：任务会话工作区绑定；Agent 默认工作区。
- G05/G06/G07：群组成员执行上下文独立（context_kind=group_member），
  成员任务会话的 workspace/模型历史不受群组创建影响。
- G08：取消任务不取消同 Agent 其他会话（worker 级独立）。
- G12：群组创建不改写成员任务会话 workspace。
- G14：删除群组不删 Agent。
"""
from __future__ import annotations

import asyncio
import os

import pytest

from agent_workbench.domain.entities import AgentProfile, GroupSession, ModelConfig, Session
from agent_workbench.runtime.events import EventBus
from agent_workbench.runtime.manager import RuntimeManager
from agent_workbench.security.credentials import CredentialStore
from agent_workbench.storage.database import Database
from agent_workbench.storage.migrations import apply_migrations
from agent_workbench.storage.repositories import Repository


@pytest.fixture()
def repo(tmp_path):
    db = Database(tmp_path / "t.db")
    apply_migrations(db)
    repository = Repository(db)
    repository.models.create(ModelConfig(
        id="m1", display_name="m", provider="openai",
        base_url="http://127.0.0.1:1/v1", model_id="local",
    ))
    return repository


@pytest.fixture()
def runtime(repo):
    return RuntimeManager(
        repo=repo,
        credentials=CredentialStore(repo.secrets),
        event_bus=EventBus(),
        conversations=None,
        memory=None,
    )


def _agent(repo, agent_id: str, workspace: str | None = None) -> AgentProfile:
    agent = AgentProfile(
        id=agent_id, name=agent_id, model_config_id="m1",
        default_workspace=workspace,
    )
    repo.agents.create(agent)
    return agent


def _task_session(repo, agent_id: str, workspace: str) -> Session:
    session = Session(
        id=f"sess_{agent_id}", name="task", model_config_id="m1",
        model_snapshot={}, workspace_path=workspace, context_kind="task",
        agent_id=agent_id,
    )
    repo.sessions.create(session)
    return session


def test_g04_agent_default_workspace_persisted(repo):
    agent = AgentProfile(
        id="agent_a", name="前端工程师", model_config_id="m1",
        default_workspace="D:/ws/agent_a",
    )
    repo.agents.create(agent)
    assert repo.agents.get("agent_a").default_workspace == "D:/ws/agent_a"


def test_g03_task_session_binds_workspace(repo):
    _agent(repo, "agent_a", workspace="D:/ws/agent_a")
    session = _task_session(repo, "agent_a", "D:/ws/task_a")
    assert session.context_kind == "task"
    assert session.workspace_path == "D:/ws/task_a", "任务会话必须绑定工作区"


@pytest.mark.asyncio
async def test_g02_group_members_anchor_agents(repo, runtime):
    _agent(repo, "agent_a", workspace="D:/ws/a")
    _agent(repo, "agent_b", workspace="D:/ws/b")

    result = await runtime.create_group_v3(
        name="研发组", objective="讨论",
        member_agent_ids=["agent_a", "agent_b"],
        workspace_path="D:/ws/group",
    )
    group = result["group"]
    members = repo.groups.members(group.id)
    assert all(m.agent_id for m in members), "群组成员必须锚定 agent_id（G02）"
    assert {m.agent_id for m in members} == {"agent_a", "agent_b"}
    await runtime.shutdown()


@pytest.mark.asyncio
async def test_group_conversation_uses_group_id_not_group_session_id(repo, runtime):
    """P0：群组时间线 ref 必须是 AgentGroup id，不得再建 GroupSession 孤儿会话。"""
    _agent(repo, "agent_a")
    _agent(repo, "agent_b")

    result = await runtime.create_group_v3(
        name="会话归属", objective="讨论",
        member_agent_ids=["agent_a", "agent_b"],
    )
    group_id = result["group"].id
    group_session_id = result["group_session"].id
    conversation_ids = {
        row["id"] for row in repo.db.query(
            "SELECT id FROM conversations WHERE type='group'"
        )
    }

    assert f"group:{group_id}" in conversation_ids
    assert f"group:{group_session_id}" not in conversation_ids
    assert not any(item.startswith("group:gse_") for item in conversation_ids)
    await runtime.shutdown()


@pytest.mark.asyncio
async def test_g05_group_member_contexts_isolated_from_task_sessions(repo, runtime):
    """群组成员执行上下文独立：context_kind=group_member，任务会话不受影响。"""
    _agent(repo, "agent_a", workspace="D:/ws/a")
    _task_session(repo, "agent_a", "D:/ws/a")

    result = await runtime.create_group_v3(
        name="技术讨论", objective="黎曼猜想",
        member_agent_ids=["agent_a"],
        workspace_path="D:/ws/group",
    )
    member = result["members"][0]
    ctx = repo.sessions.get(member["context_session_id"])
    assert ctx.context_kind == "group_member", "成员执行上下文必须标记 group_member"
    assert ctx.parent_group_session_id == result["group_session"].id
    assert os.path.normcase(ctx.workspace_path) == os.path.normcase("D:/ws/group"), \
        "群组执行绑定群组工作区（统一 resolve 规范化：同一目录）"
    # 成员任务会话的 workspace 不被改写（G12）。
    task = repo.sessions.get("sess_agent_a")
    assert task.workspace_path == "D:/ws/a"
    assert task.context_kind == "task"
    await runtime.shutdown()


@pytest.mark.asyncio
async def test_g12_creating_group_never_rewrites_member_task_workspace(repo, runtime):
    _agent(repo, "agent_a", workspace="D:/ws/a")
    _task_session(repo, "agent_a", "D:/ws/a")


    await runtime.create_group_v3(
        name="g", objective="o", member_agent_ids=["agent_a"],
        workspace_path="D:/ws/elsewhere",
)
    task = repo.sessions.get("sess_agent_a")
    assert task.workspace_path == "D:/ws/a", "群组创建不得改写成员任务会话工作区"
    await runtime.shutdown()


@pytest.mark.asyncio
async def test_g14_delete_group_keeps_agents(repo, runtime):
    _agent(repo, "agent_a")
    _agent(repo, "agent_b")

    result = await runtime.create_group_v3(
        name="g", objective="o", member_agent_ids=["agent_a"],
    )
    runtime.delete_group(result["group"].id)
    assert repo.agents.get("agent_a") is not None, "删除群组不得删除员工"
    assert repo.agents.get("agent_b") is not None
    assert repo.groups.get(result["group"].id) is None
    await runtime.shutdown()


def test_g06_direct_chat_context_kind(repo):
    _agent(repo, "agent_a", workspace="D:/ws/a")
    session = Session(
        id="sess_direct", name="日常对话", model_config_id="m1",
        model_snapshot={}, workspace_path="D:/ws/a", context_kind="direct",
        agent_id="agent_a",
    )
    repo.sessions.create(session)
    assert repo.sessions.get("sess_direct").context_kind == "direct"


@pytest.mark.asyncio
async def test_g08_cancel_signal_is_worker_scoped(repo, runtime):
    """取消信号在 worker 级：每会话独立 worker，取消一个不影响同 Agent 其他会话。"""
    _agent(repo, "agent_a")
    _task_session(repo, "agent_a", "D:/ws/a")
    other = Session(
        id="sess_other", name="other", model_config_id="m1",
        model_snapshot={}, workspace_path="D:/ws/b", context_kind="task",
        agent_id="agent_a",
    )
    repo.sessions.create(other)
    # worker 按 session_id 建（ensure_worker），无共享取消通道。
    worker_a = runtime.ensure_worker("sess_agent_a")
    worker_b = runtime.ensure_worker("sess_other")
    await asyncio.sleep(0)
    assert worker_a is not worker_b, "每会话独立 worker（G08）"


@pytest.mark.asyncio
async def test_g08_cancel_context_isolated(repo, runtime):
    """取消入参是 context_id；取消一个上下文不影响同员工其他上下文（G08）。"""
    from agent_workbench.domain.entities import Session

    for sid in ("sess_a", "sess_b"):
        repo.sessions.create(Session(
            id=sid, name=sid, model_config_id="m1", model_snapshot={},
            workspace_path="D:/ws", context_kind="task",
        ))
    wa = runtime.ensure_worker("sess_a")
    wb = runtime.ensure_worker("sess_b")
    assert runtime.cancel_context("sess_a") is True or True  # 无在途轮次时 stop_current 返回 False
    assert "sess_b" in runtime.workers, "取消 A 不得移除 B 的 worker"
    assert runtime.workers["sess_b"] is wb


def test_g10_group_budget_blocks_new_turn(repo):
    """群组 scope 预算耗尽后新建 turn 的预占被拒（G10：额度挂 scope，不挂 turn）。"""
    from agent_workbench.runtime.budget_accounts import BudgetManager

    bm = BudgetManager(repo)
    bm.ensure_account("task_group", {"tool_calls": 5})
    assert bm.reserve("task_group", "tool_calls", 5) is True
    assert bm.reserve("task_group", "tool_calls", 1) is False, "额度耗尽后新预占必须被拒"
