"""Worker 收尾证据归集：只读取 durable 记录，不启动审核端模型。"""

from __future__ import annotations

import pytest

from agent_workbench.domain.entities import (
    AgentGroup,
    AgentProfile,
    ModelConfig,
    Session,
    Task,
)
from agent_workbench.runtime.round_evidence import RoundEvidenceCollector
from agent_workbench.storage.database import Database
from agent_workbench.storage.migrations import apply_migrations
from agent_workbench.storage.repositories import Repository


def _repo(tmp_path) -> Repository:
    db = Database(tmp_path / "evidence.db")
    apply_migrations(db)
    return Repository(db)


def _session(repo: Repository, session_id: str, agent_id: str | None = None) -> Session:
    model = repo.models.create(ModelConfig(
        id="m1", display_name="Test", provider="deepseek",
        base_url="https://api.deepseek.com", model_id="deepseek-chat",
    ))
    return repo.sessions.create(Session(
        id=session_id, name=session_id, model_config_id=model.id,
        model_snapshot=model.snapshot(), agent_id=agent_id,
    ))


def _group(tmp_path) -> AgentGroup:
    return AgentGroup(
        id="g1", name="证据群", objective="修复事务边界",
        workspace_path=str(tmp_path), task_id="t1", round_no=2,
    )


def test_collector_freezes_worker_turn_durable_records(tmp_path):
    repo = _repo(tmp_path)
    _session(repo, "s-worker")
    repo.tasks.create(Task(
        id="t1", title="修复", goal="完成实现",
        acceptance={"criteria": ["回归通过"], "done_criteria": "单测通过"},
    ))
    repo.turns.create(
        turn_id="turn-1", session_id="s-worker", trigger="delivery",
        collaboration_id="c1", task_id="t1", chain_depth=1,
        trace_id="trace-1", correlation_id="trace-1", root_turn_id="turn-1",
        status="completed",
    )
    repo.tool_calls.start(
        tool_call_id="tc-1", session_id="s-worker", turn_id="turn-1",
        call_id="call-1", tool_name="run_verification",
        args={"command": "pytest tests/test_round_evidence_collector.py"}, task_id="t1",
    )
    repo.tool_calls.finish(
        session_id="s-worker", call_id="call-1", status="success",
        exit_code=0, result_text="2 passed",
    )
    repo.groups.add_group_file_write(
        group_id="g1", session_id="s-worker", turn_id="turn-1",
        tool="write_file", path="src/a.py", round_no=2,
    )
    source = tmp_path / "src"
    source.mkdir()
    (source / "a.py").write_text("ok", encoding="utf-8")

    evidence = RoundEvidenceCollector(repo).collect(
        group=_group(tmp_path), turn=repo.turns.get("turn-1"),
        output="已完成事务边界与定向测试。", member_role="speaker",
        baseline_snapshot={"src/a.py": "old-hash"},
    )

    assert evidence is not None
    assert evidence.group_id == "g1"
    assert evidence.task_id == "t1"
    assert evidence.round_no == 2
    assert evidence.objective == "修复事务边界"
    assert evidence.worker_reply == "已完成事务边界与定向测试。"
    assert evidence.worker_session_id == "s-worker"
    assert evidence.worker_turn_id == "turn-1"
    assert evidence.changed_files == ("src/a.py",)
    assert evidence.baseline_snapshot == {"src/a.py": "old-hash"}
    assert set(evidence.final_snapshot) == {"src/a.py"}
    assert evidence.acceptance_criteria == ("回归通过", "单测通过")
    assert len(evidence.tool_records) == 1
    assert evidence.tool_records[0]["tool"] == "run_verification"
    assert len(evidence.test_results) == 1
    assert evidence.test_results[0]["status"] == "passed"
    assert evidence.evidence_hash


def test_collector_skips_chat_reviewer_and_legacy_reviewer(tmp_path):
    repo = _repo(tmp_path)
    model = repo.models.create(ModelConfig(
        id="m1", display_name="Test", provider="deepseek",
        base_url="https://api.deepseek.com", model_id="deepseek-chat",
    ))
    reviewer = repo.agents.create(AgentProfile(
        id="agent-r", name="审核者", role="reviewer", model_config_id=model.id,
        execution_mode="chat_reviewer", reviewer_slot="reviewer_a",
    ))
    repo.sessions.create(Session(
        id="s-reviewer", name="s-reviewer", model_config_id=model.id,
        model_snapshot=model.snapshot(), agent_id=reviewer.id,
    ))
    legacy = repo.sessions.create(Session(
        id="s-legacy", name="s-legacy", model_config_id=model.id,
        model_snapshot=model.snapshot(),
    ))
    repo.turns.create(
        turn_id="turn-reviewer", session_id="s-reviewer", trigger="delivery",
        collaboration_id="c1", chain_depth=1, status="completed",
    )
    repo.turns.create(
        turn_id="turn-legacy", session_id="s-legacy", trigger="delivery",
        collaboration_id="c1", chain_depth=1, status="completed",
    )

    collector = RoundEvidenceCollector(repo)
    reviewer_evidence = collector.collect(
        group=_group(tmp_path), turn=repo.turns.get("turn-reviewer"),
        output="结论", member_role="reviewer",
    )
    legacy_evidence = collector.collect(
        group=_group(tmp_path), turn=repo.turns.get("turn-legacy"),
        output="结论", member_role="verifier",
    )

    assert reviewer_evidence is None
    assert legacy_evidence is None
