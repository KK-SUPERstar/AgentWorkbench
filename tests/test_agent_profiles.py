from __future__ import annotations

import pytest

from agent_workbench.application.service import AppService
from agent_workbench.domain.entities import (
    AGENT_MODE_AGENT,
    AGENT_MODE_CHAT_REVIEWER,
    CHAT_REVIEWER_PERMISSIONS,
    ModelConfig,
    REVIEWER_SLOT_A,
    REVIEWER_SLOT_B,
)
from agent_workbench.runtime.conversation import ConversationManager
from agent_workbench.runtime.events import EventBus
from agent_workbench.runtime.manager import RuntimeManager
from agent_workbench.runtime.memory import MemoryService
from agent_workbench.security.credentials import CredentialStore
from agent_workbench.storage.database import Database
from agent_workbench.storage.migrations import MIGRATIONS, apply_migrations
from agent_workbench.storage.repositories import Repository


@pytest.fixture()
def stack(tmp_path):
    db = Database(tmp_path / "agents.db")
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
    return service, runtime, model, tmp_path


@pytest.mark.asyncio
async def test_agent_profile_is_reusable_and_session_freezes_snapshot(stack):
    service, runtime, model, _tmp_path = stack
    try:
        agent = service.create_agent(
            name="审查配置", model_config_id=model.id, system_prompt="你是审查员。",
            permissions={"read": True, "write": False, "terminal": False, "dangerous": False},
            memory_scope="agent",
        )
        first = service.create_session(
            name="审查 1", agent_id=agent.id, system_prompt="只审查 diff。",
            memory_scope="session",
        )
        second = service.create_session(name="审查 2", agent_id=agent.id)
        assert first.agent_id == second.agent_id == agent.id
        assert first.agent_snapshot["name"] == "审查配置"
        assert "你是审查员。" in first.system_prompt
        assert "只审查 diff。" in first.system_prompt
        assert first.memory_scope == "session"
        # The second session keeps the Agent default; first session-override
        # does not mutate the reusable profile.
        assert second.memory_scope == "agent"
        assert service.repo.agents.session_count(agent.id) == 2
        assert service.repo.agents.get(agent.id).system_prompt == "你是审查员。"
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_chat_reviewer_profile_is_read_only_and_slot_bound(stack):
    service, runtime, model, _tmp_path = stack
    try:
        agent = service.create_agent(
            name="审查 A",
            model_config_id=model.id,
            role="reviewer",
            execution_mode=AGENT_MODE_CHAT_REVIEWER,
            reviewer_slot=REVIEWER_SLOT_A,
        )
        persisted = service.repo.agents.get(agent.id)
        assert persisted is not None
        assert persisted.execution_mode == AGENT_MODE_CHAT_REVIEWER
        assert persisted.reviewer_slot == REVIEWER_SLOT_A
        assert persisted.permissions == CHAT_REVIEWER_PERMISSIONS
        assert persisted.tool_policy == {}
        assert persisted.default_workspace is None

        session = service.create_session(name="审查会话", agent_id=agent.id)
        assert session.workspace_path is None
        assert session.permissions == CHAT_REVIEWER_PERMISSIONS
        assert session.tool_policy == {}
        assert session.agent_snapshot["execution_mode"] == AGENT_MODE_CHAT_REVIEWER
        assert session.agent_snapshot["reviewer_slot"] == REVIEWER_SLOT_A
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_chat_reviewer_rejects_slot_and_permission_violations(stack):
    service, runtime, model, _tmp_path = stack
    try:
        with pytest.raises(ValueError, match="reviewer_a 或 reviewer_b"):
            service.create_agent(
                name="缺槽位",
                model_config_id=model.id,
                execution_mode=AGENT_MODE_CHAT_REVIEWER,
            )
        with pytest.raises(ValueError, match="不能开启权限"):
            service.create_agent(
                name="越权审查",
                model_config_id=model.id,
                execution_mode=AGENT_MODE_CHAT_REVIEWER,
                reviewer_slot=REVIEWER_SLOT_B,
                permissions={"terminal": True},
            )
        with pytest.raises(ValueError, match="只能使用 API Agent"):
            service.create_agent(
                name="Native 审查",
                model_config_id=model.id,
                adapter_type="codex",
                execution_mode=AGENT_MODE_CHAT_REVIEWER,
                reviewer_slot=REVIEWER_SLOT_B,
            )
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_agent_mode_drops_reviewer_slot(stack):
    service, runtime, model, _tmp_path = stack
    try:
        agent = service.create_agent(
            name="执行者",
            model_config_id=model.id,
            role="worker",
            execution_mode=AGENT_MODE_AGENT,
            reviewer_slot=REVIEWER_SLOT_A,
        )
        persisted = service.repo.agents.get(agent.id)
        assert persisted is not None
        assert persisted.execution_mode == AGENT_MODE_AGENT
        assert persisted.reviewer_slot == ""
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_update_agent_to_chat_reviewer_forces_read_only_binding(stack):
    service, runtime, model, tmp_path = stack
    try:
        agent = service.create_agent(
            name="执行者转审核",
            model_config_id=model.id,
            role="worker",
            permissions={"write": True, "terminal": True},
            default_workspace=str(tmp_path),
        )
        agent.execution_mode = AGENT_MODE_CHAT_REVIEWER
        agent.reviewer_slot = REVIEWER_SLOT_B
        agent.permissions = {"read": True, "write": False, "terminal": False, "dangerous": False}
        agent.tool_policy = {"terminal": ["shell"]}
        agent.default_workspace = str(tmp_path)
        updated = service.update_agent(agent)
        assert updated.execution_mode == AGENT_MODE_CHAT_REVIEWER
        assert updated.reviewer_slot == REVIEWER_SLOT_B
        assert updated.permissions == CHAT_REVIEWER_PERMISSIONS
        assert updated.tool_policy == {}
        assert updated.default_workspace is None
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_session_cannot_elevate_agent_permissions_without_authorization(stack):
    service, runtime, model, tmp_path = stack
    try:
        agent = service.create_agent(
            name="只读配置", model_config_id=model.id,
            permissions={"read": True, "write": False, "terminal": False, "dangerous": False},
        )
        with pytest.raises(ValueError, match="权限提升"):
            service.create_session(
                name="越权", agent_id=agent.id,
                permissions={"write": True},
            )
        allowed = service.create_session(
            name="显式授权", agent_id=agent.id, workspace_path=str(tmp_path),
            permissions={"write": True}, allow_permission_elevation=True,
        )
        assert allowed.permissions["write"] is True
        assert allowed.permissions["read"] is True
    finally:
        await runtime.shutdown()


@pytest.mark.asyncio
async def test_legacy_session_gets_private_agent(stack):
    service, runtime, model, _tmp_path = stack
    try:
        session = service.create_session(
            name="无配置会话", model_config_id=model.id, system_prompt="旧调用方提示词",
        )
        assert session.agent_id.startswith("agent_")
        agent = service.repo.agents.get(session.agent_id)
        assert agent is not None
        assert agent.system_prompt == "旧调用方提示词"
        assert service.repo.agents.session_count(agent.id) == 1
        with pytest.raises(ValueError, match="仍有关联会话"):
            service.delete_agent(agent.id)
    finally:
        await runtime.shutdown()


def test_migration_6_backfills_one_legacy_agent_per_session(tmp_path):
    db = Database(tmp_path / "legacy.db")
    # Build a v5 database, insert two sessions with identical prompts, then
    # apply v6: they must become two independent Legacy Agents, never merged.
    for version, script in MIGRATIONS:
        if version > 5:
            break
        with db.transaction() as conn:
            conn.executescript(script)
            conn.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (?, datetime('now'))",
                (version,),
            )
    model_snapshot = '{"id":"m1","display_name":"Test","provider":"deepseek","base_url":"https://api.deepseek.com","model_id":"deepseek-v4-pro"}'
    db.execute(
        """
        INSERT INTO model_configs(
            id, display_name, provider, base_url, model_id, created_at, updated_at
        ) VALUES (?,?,?,?,?,?,?)
        """,
        ("m1", "Test", "deepseek", "https://api.deepseek.com", "deepseek-v4-pro",
         "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"),
    )
    for session_id in ("s1", "s2"):
        db.execute(
            """
            INSERT INTO sessions(
                id, name, model_config_id, model_snapshot_json, system_prompt,
                permissions_json, status, adapter_type, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (
                session_id, f"Old {session_id}", "m1", model_snapshot, "同一段提示词",
                '{"read": true, "write": false, "terminal": false, "dangerous": false}',
                "idle", "pydantic_ai", "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00",
            ),
        )
    apply_migrations(db)
    repo = Repository(db)
    first = repo.sessions.get("s1")
    second = repo.sessions.get("s2")
    assert first.agent_id == "agent_legacy_s1"
    assert second.agent_id == "agent_legacy_s2"
    assert first.agent_id != second.agent_id
    assert repo.agents.get(first.agent_id).system_prompt == "同一段提示词"
    assert repo.agents.get(second.agent_id).system_prompt == "同一段提示词"
    assert first.agent_snapshot["id"] == first.agent_id


def test_non_worker_api_agent_role_is_injected_into_runtime_instructions():
    from types import SimpleNamespace

    from agent_workbench.runtime.agent_builder import _agent_role_instruction

    reviewer = SimpleNamespace(adapter_type="pydantic_ai", agent_snapshot={"role": "reviewer"})
    assert "reviewer" in _agent_role_instruction(reviewer)

    worker = SimpleNamespace(adapter_type="pydantic_ai", agent_snapshot={"role": "worker"})
    assert _agent_role_instruction(worker) == ""

    # Codex/Web sessions are not managed by the API-Agent UI and keep no injected role.
    codex = SimpleNamespace(adapter_type="codex", agent_snapshot={"role": "reviewer"})
    assert _agent_role_instruction(codex) == ""
