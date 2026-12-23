"""Worker 收尾接线：证据在既有群组接力幂等边界内归集并发事件。"""

from __future__ import annotations

import pytest
import tempfile
from pathlib import Path

from agent_workbench.domain.entities import ModelConfig, Session
from agent_workbench.runtime.conversation import ConversationManager
from agent_workbench.runtime.events import EventBus
from agent_workbench.runtime.manager import RuntimeManager
from agent_workbench.runtime.memory import MemoryService
from agent_workbench.security.credentials import CredentialStore
from agent_workbench.storage.database import Database
from agent_workbench.storage.migrations import apply_migrations
from agent_workbench.storage.repositories import Repository

_GROUP_TEST_WS = Path(tempfile.mkdtemp(prefix="aw-evidence-relay-"))


def _repo(tmp_path) -> Repository:
    db = Database(tmp_path / "evidence-relay.db")
    apply_migrations(db)
    return Repository(db)


def _sessions(repo: Repository) -> None:
    model = repo.models.create(ModelConfig(
        id="m1", display_name="Test", provider="deepseek",
        base_url="https://api.deepseek.com", model_id="deepseek-chat",
    ))
    for session_id in ("s_user", "s_a", "s_b"):
        repo.sessions.create(Session(
            id=session_id, name=session_id, model_config_id=model.id,
            model_snapshot=model.snapshot(),
        ))


def _manager(tmp_path, repo: Repository) -> RuntimeManager:
    bus = EventBus()
    bus.set_journal(repo.events)
    return RuntimeManager(
        repo=repo,
        credentials=CredentialStore(repo.secrets),
        event_bus=bus,
        conversations=ConversationManager(tmp_path / "conversations.db"),
        memory=MemoryService(tmp_path / "memory.db", project_id="test"),
    )


async def _completed_turn(repo, session_id, collab_id, task_id, turn_id):
    return repo.turns.create(
        turn_id=turn_id, session_id=session_id, trigger="delivery",
        collaboration_id=collab_id, task_id=task_id, chain_depth=1,
        trace_id=f"trace_{turn_id}", correlation_id=f"trace_{turn_id}",
        root_turn_id=turn_id, status="completed",
    )


@pytest.mark.asyncio
async def test_worker_completion_collects_and_emits_round_evidence(tmp_path):
    repo = _repo(tmp_path)
    _sessions(repo)
    manager = _manager(tmp_path, repo)
    events: list[object] = []
    manager.event_bus.subscribe(lambda event: events.append(event))
    try:
        group = await manager.create_group(
            name="证据接力群", objective="修复登录事务",
            member_session_ids=["s_user", "s_a", "s_b"],
            roles={"s_user": "user"}, workspace_path=str(_GROUP_TEST_WS),
            handoff="task",
        )
        repo.groups.add_group_file_write(
            group_id=group.id, session_id="s_a", turn_id="turn-a1",
            tool="write_file", path="src/login.py", round_no=0,
        )
        source_dir = _GROUP_TEST_WS / "src"
        source_dir.mkdir(parents=True, exist_ok=True)
        (source_dir / "login.py").write_text("ok", encoding="utf-8")
        turn = await _completed_turn(
            repo, "s_a", group.collaboration_id, group.task_id, "turn-a1",
        )

        await manager.on_turn_completed(None, turn, "已补事务提交与回滚。", None)

        evidence_map = getattr(manager, "_round_evidence_by_group", {})
        evidence = evidence_map.get(group.id)
        assert evidence is not None
        assert evidence.worker_session_id == "s_a"
        assert evidence.worker_turn_id == "turn-a1"
        assert evidence.changed_files == ("src/login.py",)

        emitted = [event for event in events if event.kind == "group.round_evidence"]
        assert len(emitted) == 1
        payload = emitted[0].data
        assert payload["group_id"] == group.id
        assert payload["worker_turn_id"] == "turn-a1"
        assert payload["evidence"]["evidence_hash"] == evidence.evidence_hash
        assert payload["gaps"] == []
    finally:
        await manager.shutdown()
