"""双纯 Chat 审核者 Gate 接线：目标定位、并行结果落库与确定性裁决。"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

import pytest

from agent_workbench.domain.entities import AgentProfile, ModelConfig, Session
from agent_workbench.runtime.conversation import ConversationManager
from agent_workbench.runtime.events import EventBus
from agent_workbench.runtime.manager import RuntimeManager
from agent_workbench.runtime.memory import MemoryService
from agent_workbench.security.credentials import CredentialStore
from agent_workbench.storage.database import Database
from agent_workbench.storage.migrations import apply_migrations
from agent_workbench.storage.repositories import Repository

_WS = Path(tempfile.mkdtemp(prefix="aw-review-gate-"))


def _repo(tmp_path) -> Repository:
    db = Database(tmp_path / "review-gate.db")
    apply_migrations(db)
    return Repository(db)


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


def _model(repo: Repository) -> ModelConfig:
    return repo.models.create(ModelConfig(
        id="m1", display_name="Test", provider="deepseek",
        base_url="https://api.deepseek.com", model_id="deepseek-chat",
    ))


def _agent(repo: Repository, *, agent_id: str, slot: str, model_id: str) -> AgentProfile:
    return repo.agents.create(AgentProfile(
        id=agent_id, name=agent_id, role="reviewer", model_config_id=model_id,
        adapter_type="pydantic_ai", system_prompt="只读审核",
        execution_mode="chat_reviewer", reviewer_slot=slot,
    ))


def _session(repo: Repository, session_id: str, model_id: str, agent_id: str | None = None) -> Session:
    return repo.sessions.create(Session(
        id=session_id, name=session_id, model_config_id=model_id,
        model_snapshot=repo.models.get(model_id).snapshot(), agent_id=agent_id,
    ))


@pytest.mark.asyncio
async def test_reviewer_targets_bind_by_slot(tmp_path, monkeypatch: pytest.MonkeyPatch):
    repo = _repo(tmp_path)
    manager = _manager(tmp_path, repo)
    model = _model(repo)
    worker = _session(repo, "s_worker", model.id)
    a = _agent(repo, agent_id="agent_a", slot="reviewer_a", model_id=model.id)
    b = _agent(repo, agent_id="agent_b", slot="reviewer_b", model_id=model.id)
    sa = _session(repo, "s_a", model.id, a.id)
    sb = _session(repo, "s_b", model.id, b.id)

    group = await manager.create_group(
        name="gate", objective="完成验收", member_session_ids=[worker.id, sa.id, sb.id],
        roles={worker.id: "worker", sa.id: "reviewer", sb.id: "reviewer"},
        workspace_path=str(_WS), handoff="message",
    )

    target_a, err_a = manager._reviewer_target(group_id=group.id, reviewer_slot="reviewer_a")
    target_b, err_b = manager._reviewer_target(group_id=group.id, reviewer_slot="reviewer_b")
    assert err_a is None and err_b is None
    assert target_a is not None and target_b is not None
    assert target_a.session_id == sa.id
    assert target_b.session_id == sb.id
    detail = manager.group_detail(group.id)
    by_member = {item["agent_id"]: item for item in detail["members"]}
    assert by_member[a.id]["reviewer_slot"] == "reviewer_a"
    assert by_member[b.id]["reviewer_slot"] == "reviewer_b"
    assert by_member[a.id]["role"] == "reviewer_a"
    assert by_member[b.id]["role"] == "reviewer_b"
    await manager.shutdown()


@pytest.mark.asyncio
async def test_create_group_v3_rejects_reviewer_without_slot(tmp_path):
    repo = _repo(tmp_path)
    manager = _manager(tmp_path, repo)
    model = _model(repo)
    agent = repo.agents.create(AgentProfile(
        id="agent_bad", name="bad", role="reviewer", model_config_id=model.id,
        adapter_type="pydantic_ai", system_prompt="只读",
        execution_mode="chat_reviewer", reviewer_slot="",
    ))
    with pytest.raises(ValueError, match="槽位"):
        await manager.create_group_v3(
            name="gate", objective="完成验收", member_agent_ids=[agent.id],
            workspace_path=str(_WS), handoff="message",
        )
    await manager.shutdown()


@pytest.mark.asyncio
async def test_gate_blocks_when_reviewer_missing(tmp_path):
    repo = _repo(tmp_path)
    manager = _manager(tmp_path, repo)
    model = _model(repo)
    worker = _session(repo, "s_worker", model.id)
    _session(repo, "s_legacy", model.id)
    group = await manager.create_group(
        name="gate", objective="完成验收", member_session_ids=[worker.id, "s_legacy"],
        roles={worker.id: "worker"}, workspace_path=str(_WS), handoff="message",
    )
    evidence = manager._collect_round_evidence  # noqa: B018 - 存在性检查
    # 没有 Chat Reviewer 时不应进入 Gate；两个槽位缺失由 Gate 在有证据时阻塞。
    target, missing = manager._reviewer_target(group_id=group.id, reviewer_slot="reviewer_a")
    assert target is None
    assert "reviewer_a" in missing
    await manager.shutdown()


@pytest.mark.asyncio
async def test_gate_records_errors_and_blocks(tmp_path, monkeypatch: pytest.MonkeyPatch):
    repo = _repo(tmp_path)
    manager = _manager(tmp_path, repo)
    model = _model(repo)
    worker = _session(repo, "s_worker", model.id)
    a = _agent(repo, agent_id="agent_a", slot="reviewer_a", model_id=model.id)
    b = _agent(repo, agent_id="agent_b", slot="reviewer_b", model_id=model.id)
    sa = _session(repo, "s_a", model.id, a.id)
    sb = _session(repo, "s_b", model.id, b.id)
    group = await manager.create_group(
        name="gate", objective="完成验收", member_session_ids=[worker.id, sa.id, sb.id],
        roles={worker.id: "worker"}, workspace_path=str(_WS), handoff="message",
    )

    monkeypatch.setattr(
        "agent_workbench.runtime.group_ops.call_reviewer",
        _raise_first_ok_second,
    )

    evidence_payload: dict[str, Any] = {
        "group_id": group.id, "task_id": group.task_id, "round_no": 1,
        "objective": "完成验收", "worker_reply": "已完成", "baseline_snapshot": {},
        "final_snapshot": {"src/login.py": "h1"}, "diff": "", "changed_files": ["src/login.py"],
        "tool_records": [], "test_results": [], "acceptance_criteria": ["验收"],
        "worker_session_id": worker.id, "worker_turn_id": "turn-x1",
        "prior_rework": [], "evidence_hash": "fakehash",
    }
    from agent_workbench.runtime.group_review import build_round_evidence

    evidence = build_round_evidence(**{k: v for k, v in evidence_payload.items() if k != "evidence_hash"})
    result = await manager._run_review_gate(group, evidence)
    assert result["status"] == "BLOCKED"
    rounds = repo.group_reviews.reports(round_id=result["round_id"])
    assert {item["reviewer_slot"]: item["status"] for item in rounds} == {
        "reviewer_a": "completed", "reviewer_b": "failed",
    }
    body = manager._build_rework_relay_body(group, evidence, {"status": "REWORK", "reasons": ("发现问题",), "findings": ()})
    assert "REWORK" in body
    assert "阻塞发现" in body

    detail = manager.group_detail(group.id)
    assert detail["review_rounds"][0]["id"] == result["round_id"]
    assert detail["review_rounds"][0]["decision"] == "BLOCKED"
    by_slot = {item["reviewer_slot"]: item for item in detail["review_rounds"][0]["reports"]}
    assert by_slot["reviewer_a"]["verdict"] == "PASS"
    assert by_slot["reviewer_b"]["error"]
    reviewer_members = {item["agent_id"]: item for item in detail["members"]}
    assert reviewer_members[a.id]["execution_mode"] == "chat_reviewer"
    assert reviewer_members[a.id]["reviewer_slot"] == "reviewer_a"
    assert reviewer_members[b.id]["reviewer_slot"] == "reviewer_b"
    await manager.shutdown()


async def _raise_first_ok_second(target, *, evidence, reviewer_id, round_id, timeout_s=None):
    if reviewer_id == "reviewer_a":
        from agent_workbench.runtime.group_review import ReviewResult, ReviewVerdict

        return ReviewResult(
            round_id=round_id, reviewer_id=reviewer_id, verdict=ReviewVerdict.PASS,
            findings=(), summary="ok", raw={"round_id": round_id, "reviewer_id": reviewer_id},
        )
    raise RuntimeError("provider unavailable")
