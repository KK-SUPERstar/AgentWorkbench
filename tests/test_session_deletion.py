import asyncio
import json

import pytest

from pydantic_ai.conversation import Conversation
from pydantic_ai.messages import ModelRequest
from agent_workbench.adapters.codex_native import CodexThreadStore
from agent_workbench.adapters.web_profiles import WebSessionStore
from agent_workbench.application.service import AppService
from agent_workbench.domain.entities import ModelConfig


@pytest.mark.parametrize("keep", [False, True])
@pytest.mark.asyncio
async def test_session_deletion(tmp_path, monkeypatch, keep):
    monkeypatch.setenv("AGENT_WORKBENCH_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    service = AppService.create()
    received, disconnected = asyncio.Event(), asyncio.Event()

    async def hold_request(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        received.set()
        await reader.read()
        writer.close()
        await writer.wait_closed()
        disconnected.set()

    server = await asyncio.start_server(hold_request, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    model = service.save_model(ModelConfig("", "Test", "custom", f"http://127.0.0.1:{port}/v1", "local"),
                               api_key="local-test")
    victim = service.create_session(name="Original", model_config_id=model.id)
    peer = service.create_session(name="Peer", agent_id=victim.agent_id)
    sid = victim.id
    memory = service.memory
    scope = memory.session_scope(sid)
    await memory.write(scope, "private memory")
    shared = [f"agent-{victim.agent_id}", "workspace-w", "collaboration-c", memory.project_scope,
              memory.task_scope("t"), memory.session_scope(peer.id)]
    for other in shared:
        await memory.write(other, other)
    await service.conversations.store.save(Conversation(conversation_id=sid, messages=[ModelRequest.user_text_prompt("private")]))
    assert await service.conversations.store.load(sid)
    codex = CodexThreadStore()
    codex.set(sid, "home", "thread")
    web = WebSessionStore()
    web.bind(sid, "account")
    web.bind(peer.id, "account")
    worker = service.runtime.ensure_worker(sid)
    if not keep:
        service.send_message(sid, "start")
        await asyncio.wait_for(received.wait(), 20)
        service.send_message(sid, "queued")
    else:
        service.repo.messages.add(message_id="m", session_id=sid, turn_id=None,
                                  role="user", kind="text", content="private")
    await service.delete_session(sid, keep_memory=keep)
    if not keep:
        await asyncio.wait_for(disconnected.wait(), 5)
    server.close()
    await server.wait_closed()
    assert worker._closed and worker._loop_task is None
    assert sid not in service.runtime.workers
    with pytest.raises(ValueError):
        service.runtime.ensure_worker(sid)
    assert not service.get_session(sid) and service.get_session(peer.id)
    assert not await service.conversations.store.load(sid)
    assert not await memory.read(scope)
    for other in shared:
        assert (await memory.read(other)).content == other
    assert not CodexThreadStore().get(sid, "home")
    assert not web.get(sid) and web.get(peer.id)
    for table in ("messages", "turns", "tool_calls", "execution_events", "external_effects", "session_inbox"):
        assert not service.repo.db.scalar(f"SELECT count(*) FROM {table} WHERE session_id=?", (sid,))
    assert not service.repo.db.query("PRAGMA foreign_key_check")
    archives = service.deletions.archives()
    if keep:
        assert json.loads(archives[0]["files_json"]) == {"workbench/MEMORY.md": "private memory"}
        target = service.create_session(name="Target", agent_id=victim.agent_id)
        targets = service.deletions.archive_import_targets()
        scopes = {item["scope"] for item in targets}
        assert memory.session_scope(target.id) in scopes
        assert f"agent-{victim.agent_id}" in scopes
        assert not any(scope.startswith(("project-", "task-")) for scope in scopes)
        with pytest.raises(ValueError):
            await service.deletions.import_archive(sid, memory.project_scope)
        await service.deletions.import_archive(sid, memory.session_scope(target.id))
        assert (await memory.read(memory.session_scope(target.id))).content == "private memory"
        service.deletions.purge_archive(sid)
    assert not service.deletions.archives()
    await service.shutdown()

@pytest.mark.asyncio
async def test_restart_completes_original_choice_and_cleans_routing(tmp_path, monkeypatch):
    from agent_workbench.domain.entities import Collaboration, SessionSubscription

    monkeypatch.setenv("AGENT_WORKBENCH_DATA_DIR", str(tmp_path))
    service = AppService.create()
    model = service.save_model(ModelConfig("", "Test", "openai", "http://127.0.0.1:0/v1", "local"))
    victim = service.create_session(name="Removed", model_config_id=model.id)
    peer = service.create_session(name="Retained", agent_id=victim.agent_id)
    sid = victim.id
    collab = Collaboration("collab_delete", "relay", sid, peer.id, "two_way", "running")
    service.repo.collaborations.create(collab)
    service.repo.collaborations.add_member(collab.id, sid, "initiator")
    service.repo.collaborations.add_member(collab.id, peer.id, "partner")
    service.repo.deliveries.enqueue_checked(delivery_id="delivery", collaboration_id=collab.id,
        sender_session_id=sid, recipient_session_id=peer.id, source_turn_id=None, causation_id=None, body="private")
    service.repo.subscriptions.create(SessionSubscription("sub", peer.id, source_session_ids=[sid, peer.id]))
    await service.memory.write(service.memory.session_scope(sid), "archive me")
    mapping = WebSessionStore().path
    mapping.write_text("invalid JSON", encoding="utf-8")
    with pytest.raises(ValueError):
        await service.delete_session(sid, keep_memory=True)
    with pytest.raises(ValueError):
        service.send_message(sid, "blocked")
    with pytest.raises(ValueError, match="原选项"):
        await service.delete_session(sid, keep_memory=False)
    assert service.get_session(sid)
    assert not service.deletions.archives()
    await service.shutdown()
    mapping.write_text("{}", encoding="utf-8")
    reopened = AppService.create()
    try:
        with pytest.raises(ValueError, match="正在删除"):
            reopened.send_message(sid, "before startup recovery")
        assert sid not in reopened.runtime.workers
        await reopened.start()
        assert not reopened.get_session(sid)
        assert reopened.deletions.archives()[0]["name"] == victim.name
        assert not reopened.repo.collaborations.get(collab.id)
        assert not reopened.repo.db.scalar("SELECT count(*) FROM deliveries")
        assert reopened.repo.subscriptions.get("sub").source_session_ids == [peer.id]
        assert not reopened.repo.db.query("PRAGMA foreign_key_check")
    finally:
        await reopened.shutdown()


@pytest.mark.asyncio
async def test_pending_archive_protects_memory_after_storage_failure(tmp_path, monkeypatch):
    import sqlite3

    monkeypatch.setenv("AGENT_WORKBENCH_DATA_DIR", str(tmp_path))
    service = AppService.create()
    model = service.save_model(ModelConfig("", "Test", "custom", "http://127.0.0.1:0/v1", "local"))
    session = service.create_session(name="Pending archive", model_config_id=model.id)
    scope = service.memory.session_scope(session.id)
    try:
        await service.write_memory(scope, "keep this")
        service.repo.db.execute("CREATE TRIGGER fail_archive BEFORE INSERT ON archived_session_memories "
                                "BEGIN SELECT RAISE(ABORT,'archive unavailable'); END")
        with pytest.raises(sqlite3.IntegrityError, match="archive unavailable"):
            await service.delete_session(session.id, keep_memory=True)
        with pytest.raises(ValueError, match="正在删除"):
            await service.delete_memory(scope)
        service.repo.db.execute("DROP TRIGGER fail_archive")
        await service.delete_session(session.id, keep_memory=True)
        assert json.loads(service.deletions.archives()[0]["files_json"]) == {"workbench/MEMORY.md": "keep this"}
    finally:
        await service.shutdown()
