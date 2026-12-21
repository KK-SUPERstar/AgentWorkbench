"""ContextManager（服务，不是 Agent）语义保留/执行器/安全边界测试。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_workbench.domain.entities import AgentGroup, ModelConfig, Session, Task
from agent_workbench.runtime.context_manager import (
    CONTEXT_MANAGER_SETTINGS_KEY,
    ContextManager,
    ContextManagerSettings,
    _find_active_start,
    ExternalCompactionExecutor,
)
from agent_workbench.runtime.events import EventBus
from agent_workbench.runtime.metrics import RuntimeMetrics
from agent_workbench.storage.database import Database
from agent_workbench.storage.migrations import apply_migrations
from agent_workbench.storage.repositories import Repository


def _repo(tmp_path: Path) -> Repository:
    db = Database(tmp_path / "ctx.db")
    apply_migrations(db)
    return Repository(db)


def _seed(repo: Repository):
    model = repo.models.create(ModelConfig(
        id="m1", display_name="T", provider="deepseek",
        base_url="https://api.deepseek.com", model_id="deepseek-chat", context_limit=8000,
    ))
    repo.sessions.create(Session(
        id="s1", name="长任务会话", model_config_id=model.id, model_snapshot=model.snapshot(),
    ))
    repo.tasks.create(Task(
        id="t1", title="发布 v0.1.0", goal="完成上下文管理并验证 755+ 测试",
        acceptance={"criteria": ["pytest 全量通过", "前端构建成功"]},
    ), session_ids=["s1"])
    repo.turns.create(turn_id="old_turn", session_id="s1", trigger="user")
    repo.turns.create(turn_id="t_old", session_id="s1", trigger="user")
    repo.turns.create(turn_id="t_active", session_id="s1", trigger="user")
    repo.turns.create(turn_id="t_new", session_id="s1", trigger="user")
    repo.groups.create(AgentGroup(
        id="g1", name="验收群", objective="交付可验证的上下文管理", round_no=2, task_id="t1",
    ))
    repo.groups.add_intent_signal(
        group_id="g1", session_id="s1", turn_id=None, kind="need_info",
        reason="请确认 external 执行器是否启用", scope="group",
    )
    repo.groups.add_intent_signal(
        group_id="s1", session_id="s1", turn_id=None, kind="blocked",
        reason="等待用户回答单聊问题", scope="session",
    )
    repo.groups.add_done_criteria_report(
        group_id="g1", session_id="s1", turn_id=None, satisfied=False,
        evidence="run_verification exit=1", round_no=2,
    )
    repo.tool_calls.start(
        tool_call_id="tc1", session_id="s1", turn_id="old_turn",
        call_id="c1", tool_name="write_file", args={"path": "src/agent_workbench/runtime/context_manager.py"},
    )
    repo.tool_calls.finish(
        session_id="s1", call_id="c1", status="finished", result_text="written",
    )
    repo.tool_calls.start(
        tool_call_id="tc2", session_id="s1", turn_id="old_turn",
        call_id="c2", tool_name="run_verification", args={"kind": "test", "command": "pytest -q"},
    )
    repo.tool_calls.finish(
        session_id="s1", call_id="c2", status="finished", exit_code=0, stdout="755 passed",
    )
    return model


def test_pin_extractor_rebuilds_facts_from_existing_tables_and_bounds_tokens(tmp_path):
    repo = _repo(tmp_path)
    _seed(repo)
    manager = ContextManager(repo)
    block = manager.build_pinned_block("s1", turn_id="turn_active", group_id="g1")
    assert "<pinned-facts" in block and "</pinned-facts>" in block
    assert "need_info" in block and "请确认 external 执行器是否启用" in block
    assert "blocked" in block and "等待用户回答单聊问题" in block
    assert "发布 v0.1.0" in block and "完成上下文管理" in block
    assert "src/agent_workbench/runtime/context_manager.py" in block
    assert "pytest -q" in block and "exit=0" in block
    assert "satisfied=False" in block and "run_verification exit=1" in block

    # 预算裁剪：显式标记且估算 token 不超预算（保留头部高优信号）。
    small = ContextManager(repo)
    small.repo.settings.set_json(CONTEXT_MANAGER_SETTINGS_KEY, {"pinned_max_tokens": 120})
    trimmed = small.build_pinned_block("s1", turn_id="turn_active", group_id="g1")
    from agent_workbench.runtime.context_budget import estimate_tokens

    assert estimate_tokens(trimmed) <= 120
    assert "pinned-facts 已按 token 预算截断" in trimmed
    assert "need_info" in trimmed


def test_settings_validation_and_persistence(tmp_path):
    repo = _repo(tmp_path)
    manager = ContextManager(repo)
    default = manager.get_settings()
    assert default.enabled is True and default.executor == "builtin"
    assert (default.pre_fraction, default.snapshot_fraction, default.compact_fraction, default.force_fraction) == (
        0.40, 0.60, 0.75, 0.90,
    )
    with pytest.raises(ValueError, match="pre < snapshot < compact"):
        manager.update_settings({"pre_fraction": 0.80})
    with pytest.raises(ValueError, match="external"):
        manager.update_settings({"executor": "external"})
    with pytest.raises(ValueError, match="external_ack_full_history"):
        manager.update_settings({
            "executor": "external", "external_base_url": "https://summary.example/v1",
            "external_model": "cheap-summarizer",
        })
    with pytest.raises(ValueError, match="未知配置项"):
        manager.update_settings({"nope": 1})
    updated = manager.update_settings({
        "executor": "external", "external_base_url": "https://summary.example/v1",
        "external_model": "cheap-summarizer", "compact_fraction": 0.70,
        "pre_fraction": 0.35, "snapshot_fraction": 0.55, "force_fraction": 0.92,
        "external_ack_full_history": True,
    })
    assert updated["executor"] == "external"
    assert updated["external_ack_full_history"] is True
    assert updated["external_include_tool_results"] is False
    assert updated["external_api_key_configured"] is False
    assert manager.get_settings().compact_fraction == 0.70
    # 关闭后不注入 pinned facts，不挂载托管执行者。
    manager.update_settings({"enabled": False})
    assert manager.build_pinned_block("s1", group_id="g1") == ""


def test_original_transcript_excludes_active_turn_and_preserves_watermark(tmp_path):
    repo = _repo(tmp_path)
    _seed(repo)
    repo.messages.add(
        message_id="m_old_user", session_id="s1", turn_id="t_old", role="user", kind="text",
        content="请实现 ContextManager 的语义保留，并保留 open signal",
    )
    repo.messages.add(
        message_id="m_old_asst", session_id="s1", turn_id="t_old", role="assistant", kind="text",
        content="已实现 PinExtractor 与 PinnedFactsBlock。",
    )
    repo.messages.add(
        message_id="m_active", session_id="s1", turn_id="t_active", role="user", kind="text",
        content="ACTIVE_TURN_SECRET 不应进入稳定段摘要",
    )
    manager = ContextManager(repo)
    built = manager.build_original_transcript("s1", turn_id="t_active")
    assert "ContextManager 的语义保留" in built["transcript"]
    assert "ACTIVE_TURN_SECRET" not in built["transcript"]
    assert built["watermark"] == 2
    assert built["message_count"] == 2
    assert "write_file" in built["transcript"]
    assert built["source_message_ids"] == ["m_old_user", "m_old_asst"]


def _ctx(session_id="s1", turn_id="t_new"):
    deps = SimpleNamespace(session_id=session_id, turn_id=turn_id, group_id="g1", active_user_message="")
    return SimpleNamespace(deps=deps, model=None)


def test_external_executor_success_and_failure_fallback_with_cooldown(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    _seed(repo)
    metrics = RuntimeMetrics()
    manager = ContextManager(repo, event_bus=EventBus(), metrics=metrics)
    manager.update_settings({
        "executor": "external", "external_base_url": "https://summary.example/v1",
        "external_model": "cheap", "cooldown_seconds": 120, "external_ack_full_history": True,
    })
    strategy = manager.build_strategy(active_message="")
    ctx = _ctx()

    async def fake_builtin(strat, input_text, run_ctx):
        assert "<pinned-facts" in input_text
        assert "need_info" in input_text
        return "## Intent\n保留目标与 open signal\n## Open signals and blockers\nneed_info"

    monkeypatch.setattr(manager.builtin_executor, "summarize", fake_builtin)
    calls = {"n": 0}

    def ok_request(prompt: str) -> str:
        calls["n"] += 1
        assert "need_info" in prompt
        assert "sk-" not in prompt or "[REDACTED]" in prompt
        return "## Intent\nEXTERNAL OK\n## Open signals and blockers\nneed_info"

    monkeypatch.setattr(ExternalCompactionExecutor, "_request", lambda self, prompt: ok_request(prompt))
    text, meta = asyncio_run(manager.summarize(strategy, [], ctx))
    assert meta["executor"] == "external" and meta["fallback_used"] is False
    assert "EXTERNAL OK" in text and calls["n"] == 1

    def fail_request(prompt: str) -> str:
        calls["n"] += 1
        raise RuntimeError("upstream 503 token=sk-super-secret-123456")

    monkeypatch.setattr(ExternalCompactionExecutor, "_request", lambda self, prompt: fail_request(prompt))
    text2, meta2 = asyncio_run(manager.summarize(strategy, [], ctx))
    assert meta2["fallback_used"] is True
    assert meta2["executor"] == "builtin_fallback"
    assert "sk-super-secret" not in meta2["fallback_reason"]
    assert "保留目标与 open signal" in text2
    assert metrics.counters.get("compaction.external_failures_total") == 1
    assert manager._external_cooldown_until > 0

    # 冷却期内不再打 external，直接走 builtin。
    before = calls["n"]
    text3, meta3 = asyncio_run(manager.summarize(strategy, [], ctx))
    assert calls["n"] == before
    assert meta3["fallback_used"] is True and "保留目标" in text3


def asyncio_run(coro):
    import asyncio
    return asyncio.run(coro)


def test_active_turn_never_compacted_and_audit_uses_context_manifests(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    _seed(repo)
    for index in range(1, 21):
        repo.messages.add(
            message_id=f"old_{index}", session_id="s1", turn_id="t_old", role="user" if index % 2 else "assistant",
            kind="text", content=f"稳定历史消息 {index} goal=完成上下文管理",
        )
    repo.messages.add(
        message_id="active_1", session_id="s1", turn_id="t_active", role="user", kind="text",
        content="ACTIVE_ASK：本轮活跃问题不能进压缩",
    )
    metrics = RuntimeMetrics()
    manager = ContextManager(repo, event_bus=EventBus(), metrics=metrics)
    strategy = manager.build_strategy(active_message="ACTIVE_ASK：本轮活跃问题不能进压缩")
    ctx = _ctx(turn_id="t_active")
    ctx.deps.active_user_message = "ACTIVE_ASK：本轮活跃问题不能进压缩"
    seen_prompts: list[str] = []

    async def fake_builtin(strat, input_text, run_ctx):
        seen_prompts.append(input_text)
        return "## Intent\n目标：完成上下文管理\n## Open signals and blockers\nneed_info 请确认 external 执行器是否启用"

    monkeypatch.setattr(manager.builtin_executor, "summarize", fake_builtin)

    from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, ToolReturnPart, UserPromptPart

    messages = []
    for index in range(24):
        if index % 2 == 0:
            messages.append(ModelRequest(parts=[UserPromptPart(content=f"old user {index}")]))
        else:
            messages.append(ModelResponse(parts=[TextPart(content=f"old assistant {index}")]))
    active_messages = [ModelRequest(parts=[UserPromptPart(content="ACTIVE_ASK：本轮活跃问题不能进压缩")])]
    for index in range(15):
        active_messages.append(ModelResponse(parts=[TextPart(content=f"active output {index}")]))
        active_messages.append(ModelRequest(parts=[ToolReturnPart(
            tool_name="read_file", content=f"ACTIVE_TOOL_LOOP_{index}", tool_call_id=f"call_{index}",
        )]))
    all_messages = messages + active_messages
    assert _find_active_start(all_messages, "ACTIVE_ASK：本轮活跃问题不能进压缩") == len(messages)

    compacted = asyncio_run(strategy.compact(all_messages, ctx))
    assert compacted is not all_messages and len(compacted) < len(all_messages)
    assert len(active_messages) + len(messages) - len(compacted) >= 0
    # 活跃 turn 最后 15 条消息仍在保留尾部（摘要替换了稳定旧段 + 活跃 turn 之前部分？）
    # 关键约束：当前 ask 永远保留；活跃 turn 的 START 标记在活跃段开头，若被切割则失败。
    from pydantic_ai.messages import CompactionPart

    has_summary = any(
        isinstance(m, ModelRequest) and any(isinstance(p, CompactionPart) for p in m.parts)
        for m in compacted
    )
    assert has_summary
    active_texts = [m.parts[0].content for m in active_messages if isinstance(m, ModelResponse)]
    kept_texts = [p.content for m in compacted if isinstance(m, ModelResponse) for p in m.parts if isinstance(p, TextPart)]
    assert all(text in kept_texts for text in active_texts)
    # 当前 ask 原文保留。
    prompt_texts = [p.content for m in compacted if isinstance(m, ModelRequest) for p in m.parts if isinstance(p, UserPromptPart)]
    assert "ACTIVE_ASK：本轮活跃问题不能进压缩" in prompt_texts
    # 活跃 turn 的 tool return 也原样保留（不被摘要）。
    tool_returns = [p.content for m in compacted if isinstance(m, ModelRequest) for p in m.parts if isinstance(p, ToolReturnPart)]
    assert "ACTIVE_TOOL_LOOP_0" in tool_returns and "ACTIVE_TOOL_LOOP_14" in tool_returns
    # 摘要输入来自原始消息表 + pinned facts，不含旧摘要/活跃问题。
    assert seen_prompts and "稳定历史消息 1" in seen_prompts[0]
    assert "ACTIVE_ASK" not in seen_prompts[0]
    assert "need_info" in seen_prompts[0] and "完成上下文管理" in seen_prompts[0]

    audit = manager.snapshot()["last_audit"]
    assert audit is not None
    assert audit["ok"] is True
    assert audit["stable_only"] is True and audit["incremental"] is False
    assert audit["executor"] == "builtin"
    assert audit["source_watermark"] == 20
    assert audit["tokens_after"] < audit["tokens_before"]
    assert audit["switch_point"] == "model_request_gap"
    assert audit["pinned_hash"]
    row = repo.db.query_one(
        "SELECT * FROM context_manifests WHERE adapter_id=? AND step=901", ("context_manager_audit",),
    )
    assert row is not None
    payload = json.loads(row["intent_audit_json"])
    assert payload["compaction"]["source_watermark"] == 20
    assert metrics.counters.get("compaction.runs_total") == 1
    assert metrics.counters.get("compaction.tokens_before_total") > 0


def test_before_turn_applies_prepared_background_cache_only_at_boundary(tmp_path):
    repo = _repo(tmp_path)
    _seed(repo)
    manager = ContextManager(repo)
    from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart

    original = [
        ModelRequest(parts=[UserPromptPart(content="old user")]),
        ModelResponse(parts=[TextPart(content="old answer")]),
    ]
    prepared = [ModelRequest(parts=[UserPromptPart(content="summary")])]
    manager._prepared["s1"] = {
        "source_len": len(original),
        "source_tail": manager._tail_key(original),
        "messages": prepared,
        "trigger": "pre",
    }
    conversation = SimpleNamespace(messages=list(original), new_message_index=2)
    model_config = SimpleNamespace(context_limit=100_000)
    deps = SimpleNamespace(active_user_message="")
    result = asyncio_run(manager.before_turn(
        session_id="s1", turn_id="t_new", conversation=conversation,
        model_config=model_config, api_key="k", deps=deps,
    ))
    assert result["action"] == "applied_background"
    assert conversation.messages == prepared
    assert conversation.new_message_index == 0

    # 不匹配的快照不应用（原子切换：历史变了就丢弃缓存）。
    conversation2 = SimpleNamespace(messages=list(original), new_message_index=2)
    manager._prepared["s1"] = {
        "source_len": len(original),
        "source_tail": "other-tail",
        "messages": prepared,
        "trigger": "pre",
    }
    manager2 = ContextManager(repo)
    manager2._prepared["s1"] = manager._prepared["s1"]
    result2 = asyncio_run(manager2.before_turn(
        session_id="s1", turn_id="t_new", conversation=conversation2,
        model_config=model_config, api_key="k", deps=deps,
    ))
    assert result2["action"] != "applied_background"
    assert conversation2.messages == original


def test_threshold_classification_and_r03_not_replaced(tmp_path):
    repo = _repo(tmp_path)
    manager = ContextManager(repo)
    settings = manager.get_settings()
    assert manager.classify_threshold(0.39, settings) == "below"
    assert manager.classify_threshold(0.40, settings) == "pre"
    assert manager.classify_threshold(0.60, settings) == "snapshot"
    assert manager.classify_threshold(0.75, settings) == "compact"
    assert manager.classify_threshold(0.90, settings) == "force"
    # PinnedFactsBlock 是叠在 R-03 之上的独立块，不修改 context_budget 的记忆预算口径。
    from agent_workbench.runtime.context_budget import (
        MEMORY_BUDGET_FRACTION, PINNED_FACTS_BUDGET_FRACTION, memory_budget_tokens, pinned_budget_tokens,
    )

    assert MEMORY_BUDGET_FRACTION == 0.25
    assert memory_budget_tokens(8000) == 2000
    # pinned facts 是第二个独立静态切片：最多窗口 12.5%，静态注入总上限 37.5%。
    assert PINNED_FACTS_BUDGET_FRACTION == 0.125
    assert pinned_budget_tokens(5000, 8000) == 1000
    assert memory_budget_tokens(8000) + pinned_budget_tokens(5000, 8000) <= int(8000 * 0.375)

def test_agent_builder_mounts_context_manager_and_injects_pinned_facts(tmp_path, monkeypatch):
    from pydantic_ai.models.test import TestModel

    import agent_workbench.runtime.agent_builder as builder
    from agent_workbench.domain.entities import ModelConfig, Session
    from agent_workbench.runtime.context_manager import ManagedSummarizingCompaction
    from agent_workbench.tools.context import SessionDeps

    monkeypatch.setattr(builder, "build_model", lambda *a, **k: TestModel())
    session = Session(
        id="s-pin", name="t", model_config_id="m", model_snapshot={},
        workspace_path=str(tmp_path), permissions={"read": True},
    )
    model_config = ModelConfig(
        id="m", display_name="t", provider="openai", base_url="", model_id="x", context_limit=32000,
    )

    class _FakeManager:
        def get_settings(self):
            from agent_workbench.runtime.context_manager import ContextManagerSettings
            return ContextManagerSettings()

        def snapshot(self):
            return {"enabled": True, "executor": "builtin", "thresholds": {"compact_fraction": 0.75}}

        def build_strategy(self, *, active_message="", switch_point=""):
            return ManagedSummarizingCompaction(
                manager=self, conversation_context=None, keep_messages=12,
            )

    fake = _FakeManager()
    deps = SessionDeps(
        session_id="s-pin", session_name="t", workspace_root=tmp_path,
        permissions={"read": True}, attachments_dir=tmp_path,
        context_manager=fake, pinned_facts='<pinned-facts source="runtime-tables">GOAL-42</pinned-facts>',
        active_user_message="continue",
    )
    agent = builder.build_agent(session, model_config, "k", deps)
    instructions = "\n".join(str(getattr(item, "instruction", item)) for item in agent._instructions)
    assert "GOAL-42" in instructions
    assert "pinned facts" in instructions
    strategy = fake.build_strategy(active_message="continue")
    assert strategy.incremental is False
    assert strategy.keep_messages == 12


def test_rebuild_preserves_tool_pairs_across_keep_boundary_and_latest_active_turn(tmp_path, monkeypatch):
    """P0-1：incremental=False 重建仍须保住 tool_call/tool_return 配对；重复 ask 命中最新。"""
    from pydantic_ai.messages import (
        ModelRequest, ModelResponse, TextPart, ToolCallPart, ToolReturnPart, UserPromptPart,
    )

    repo = _repo(tmp_path)
    _seed(repo)
    for index in range(1, 5):
        repo.messages.add(
            message_id=f"pair_old_{index}", session_id="s1", turn_id="t_old",
            role="user" if index % 2 else "assistant", kind="text",
            content=f"stable history {index}",
        )
    manager = ContextManager(repo)
    strategy = manager.build_strategy(active_message="")
    strategy.keep_messages = 2

    async def fake_builtin(strat, input_text, run_ctx):
        return "## Intent\n保留 stable history 与工具配对"

    monkeypatch.setattr(manager.builtin_executor, "summarize", fake_builtin)
    ctx = _ctx(turn_id="t_old")
    messages = [
        ModelRequest(parts=[UserPromptPart(content="old user")]),
        ModelResponse(parts=[TextPart(content="old answer")]),
        ModelRequest(parts=[UserPromptPart(content="more")]),
        ModelResponse(parts=[
            TextPart(content="calling tool"),
            ToolCallPart(tool_name="read_file", args={"path": "a.py"}, tool_call_id="pair-1"),
        ]),
        ModelRequest(parts=[ToolReturnPart(
            tool_name="read_file", content="TOOL_RETURN_PAIR_CONTENT", tool_call_id="pair-1",
        )]),
        ModelResponse(parts=[TextPart(content="tail answer")]),
    ]
    compacted = asyncio_run(strategy.compact(messages, ctx))

    calls = [
        part.tool_call_id for message in compacted if isinstance(message, ModelResponse)
        for part in message.parts if isinstance(part, ToolCallPart)
    ]
    returns = [
        part.tool_call_id for message in compacted if isinstance(message, ModelRequest)
        for part in message.parts if isinstance(part, ToolReturnPart)
    ]
    assert "pair-1" in calls and calls == returns, (calls, returns)

    duplicate = [
        ModelRequest(parts=[UserPromptPart(content="继续")]),
        ModelResponse(parts=[TextPart(content="old result")]),
        ModelRequest(parts=[UserPromptPart(content="继续")]),
        ModelResponse(parts=[TextPart(content="new active result")]),
    ]
    assert _find_active_start(duplicate, "继续") == 2


def test_prepared_snapshot_applies_prefix_when_new_messages_appended(tmp_path):
    """P0-2：快照生成后追加了新用户消息时，按前缀匹配应用而不是整份作废。"""
    repo = _repo(tmp_path)
    _seed(repo)
    manager = ContextManager(repo)
    from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart

    original = [
        ModelRequest(parts=[UserPromptPart(content="old user")]),
        ModelResponse(parts=[TextPart(content="old answer")]),
    ]
    prepared = [ModelRequest(parts=[UserPromptPart(content="summary")])]
    appended_ask = ModelRequest(parts=[UserPromptPart(content="new ask after snapshot")])
    manager._prepared["s1"] = {
        "source_len": len(original),
        "source_tail": manager._tail_key(original),
        "source_prefix": manager._prefix_key(original),
        "messages": prepared,
        "trigger": "pre",
    }
    conversation = SimpleNamespace(
        messages=[*original, appended_ask], new_message_index=len(original) + 1,
    )
    model_config = SimpleNamespace(context_limit=100_000)
    deps = SimpleNamespace(active_user_message="")
    result = asyncio_run(manager.before_turn(
        session_id="s1", turn_id="t_new", conversation=conversation,
        model_config=model_config, api_key="k", deps=deps,
    ))
    assert result["action"] == "applied_background"
    assert result["appended_messages"] == 1
    assert conversation.messages == [*prepared, appended_ask]
    assert conversation.new_message_index == 0


def test_force_threshold_blocks_and_emits_event_when_compaction_fails(tmp_path, monkeypatch):
    """P0-4：90% 强制保护不能只是配置校验；压缩失败时必须返回 blocked 并通知。"""
    import agent_workbench.runtime.context_manager as cm

    repo = _repo(tmp_path)
    _seed(repo)
    bus = EventBus()
    received: list[object] = []
    bus.subscribe(received.append)
    metrics = RuntimeMetrics()
    manager = ContextManager(repo, event_bus=bus, metrics=metrics)
    from pydantic_ai.messages import ModelRequest, UserPromptPart

    conversation = SimpleNamespace(
        messages=[ModelRequest(parts=[UserPromptPart(content="huge context")])],
        new_message_index=1,
    )
    monkeypatch.setattr(cm, "estimate_token_count", lambda messages: 9000)

    async def fail_compact(*args, **kwargs):
        raise RuntimeError("compaction model down")

    monkeypatch.setattr(cm, "compact_now", fail_compact)
    import agent_workbench.providers.factory as factory
    monkeypatch.setattr(factory, "build_model", lambda *a, **k: SimpleNamespace())
    model_config = SimpleNamespace(context_limit=8000)
    deps = SimpleNamespace(active_user_message="")
    result = asyncio_run(manager.before_turn(
        session_id="s1", turn_id="t_new", conversation=conversation,
        model_config=model_config, api_key="k", deps=deps,
    ))
    assert result["action"] == "blocked"
    assert result["reason"] == "force_compaction_failed"
    assert conversation.messages[0].parts[0].content == "huge context"
    assert metrics.counters.get("compaction.force_blocked_total") == 1
    blocked_events = [
        e for e in received
        if getattr(e, "kind", None) == "context_manager"
        and getattr(e, "data", {}).get("status") == "context_limit_blocked"
    ]
    assert blocked_events and blocked_events[-1].data["warnings"] == ["force_failed"]
    assert blocked_events[-1].data["block_cooldown_seconds"] == 60
    assert result["retry_after_s"] == 60
    # 冷却期止损：第二条新消息不再重试压缩、不重复阻断/弹 toast；但仍超过 force 阈值
    # 时必须继续硬阻断以保护窗口，只是不再重复 emit 事件。
    second = asyncio_run(manager.before_turn(
        session_id="s1", turn_id="t_new2", conversation=conversation,
        model_config=model_config, api_key="k", deps=deps,
    ))
    assert second["action"] == "blocked"
    assert second["reason"] == "cooldown_still_over_limit"
    assert second["retry_after_s"] > 0
    assert metrics.counters.get("compaction.force_blocked_total") == 1
    assert metrics.counters.get("compaction.force_cooldown_blocked_total") == 1
    assert metrics.counters.get("compaction.force_cooldown_skipped_total") is None
    assert len(blocked_events) == 1
    # 冷却期内上下文低于 force 阈值时放行，不再尝试注定失败的压缩。
    monkeypatch.setattr(cm, "estimate_token_count", lambda messages: 7000)
    skipped = asyncio_run(manager.before_turn(
        session_id="s1", turn_id="t_new2b", conversation=conversation,
        model_config=model_config, api_key="k", deps=deps,
    ))
    assert skipped["action"] == "cooldown_skipped"
    assert metrics.counters.get("compaction.force_cooldown_skipped_total") == 1
    monkeypatch.setattr(cm, "estimate_token_count", lambda messages: 9000)
    # 手动保存设置立即重置冷却，可重新尝试。
    manager.update_settings({})
    assert metrics.counters.get("compaction.force_cooldown_reset_total") == 1
    third = asyncio_run(manager.before_turn(
        session_id="s1", turn_id="t_new3", conversation=conversation,
        model_config=model_config, api_key="k", deps=deps,
    ))
    assert third["action"] == "blocked"
    assert metrics.counters.get("compaction.force_blocked_total") == 2
    assert cm.ContextForceBlockedError.__name__ == "ContextForceBlockedError"


def test_zero_block_cooldown_disables_cooldown_and_metrics_exposed(tmp_path, monkeypatch):
    """block_cooldown_seconds=0 表示禁用冷却；冷却/暂停计数进入 metrics_snapshot。"""
    import agent_workbench.runtime.context_manager as cm
    import agent_workbench.providers.factory as factory
    from agent_workbench.runtime.observability import ObservabilityMixin
    from pydantic_ai.messages import ModelRequest, UserPromptPart
    from types import SimpleNamespace

    repo = _repo(tmp_path)
    _seed(repo)
    metrics = RuntimeMetrics()
    manager = ContextManager(repo, metrics=metrics)
    manager.update_settings({"block_cooldown_seconds": 0})
    conversation = SimpleNamespace(
        messages=[ModelRequest(parts=[UserPromptPart(content="huge context")])],
        new_message_index=1,
    )
    monkeypatch.setattr(cm, "estimate_token_count", lambda messages: 9000)
    monkeypatch.setattr(factory, "build_model", lambda *a, **k: SimpleNamespace())

    async def fail_compact(*args, **kwargs):
        raise RuntimeError("compaction model down")

    monkeypatch.setattr(cm, "compact_now", fail_compact)
    model_config = SimpleNamespace(context_limit=8000)
    deps = SimpleNamespace(active_user_message="")
    first = asyncio_run(manager.before_turn(
        session_id="s1", turn_id="t1", conversation=conversation,
        model_config=model_config, api_key="k", deps=deps,
    ))
    assert first["action"] == "blocked"
    assert first["retry_after_s"] == 0
    assert manager._force_cooldown_remaining("s1") == 0
    second = asyncio_run(manager.before_turn(
        session_id="s1", turn_id="t2", conversation=conversation,
        model_config=model_config, api_key="k", deps=deps,
    ))
    assert second["action"] == "blocked"
    assert metrics.counters.get("compaction.force_blocked_total") == 2

    dummy = SimpleNamespace(
        workers={},
        repo=SimpleNamespace(deliveries=SimpleNamespace(status_counts=lambda: {"queued": 0})),
        metrics=metrics,
        idle_scan_interval=1.0,
        context_manager=manager,
    )
    snapshot = ObservabilityMixin.metrics_snapshot(dummy)
    compaction = snapshot["compaction"]
    assert compaction["force_blocked_total"] == 2
    assert compaction["force_cooldown_skipped_total"] == 0
    assert compaction["force_cooldown_blocked_total"] == 0
    assert compaction["auto_compaction_paused_total"] == 0


def test_external_strips_tool_results_by_default_and_requires_ack(tmp_path, monkeypatch):
    """P0-5：External 默认剥离工具消息/结果；显式打开才发送，并必须确认全历史授权。"""
    repo = _repo(tmp_path)
    _seed(repo)
    repo.messages.add(
        message_id="x_user", session_id="s1", turn_id="t_old", role="user", kind="text",
        content="USER_VISIBLE_CONTEXT",
    )
    repo.messages.add(
        message_id="x_tool", session_id="s1", turn_id="t_old", role="assistant", kind="tool_result",
        content="TOOL_RESULT_ONLY_SECRET",
    )
    manager = ContextManager(repo)
    manager.update_settings({
        "executor": "external", "external_base_url": "https://summary.example/v1",
        "external_model": "cheap", "external_ack_full_history": True,
    })
    prompts: list[str] = []

    def capture(self, prompt: str) -> str:
        prompts.append(prompt)
        return "## Intent\nok\n## Open signals and blockers\nnone"

    monkeypatch.setattr(ExternalCompactionExecutor, "_request", capture)
    strategy = manager.build_strategy(active_message="")
    # 当前 turn=t_new，messages 所属 t_old 属于已稳定历史。
    ctx = _ctx(turn_id="t_new")
    _, meta = asyncio_run(manager.summarize(strategy, [], ctx))
    assert meta["executor"] == "external"
    assert meta["external_tool_results_included"] is False
    assert "USER_VISIBLE_CONTEXT" in prompts[-1]
    assert "TOOL_RESULT_ONLY_SECRET" not in prompts[-1]
    assert "RUN_OUTPUT_SECRET" not in prompts[-1]

    with pytest.raises(ValueError, match="external_ack_full_history"):
        manager.update_settings({"external_ack_full_history": False})
    manager.update_settings({"external_include_tool_results": True})
    _, meta2 = asyncio_run(manager.summarize(strategy, [], ctx))
    assert meta2["external_tool_results_included"] is True
    assert "TOOL_RESULT_ONLY_SECRET" in prompts[-1]


def test_context_manifest_readers_isolate_compaction_audit_by_adapter_id(tmp_path):
    """P0-3：context_manifests 普通读取默认排除 context_manager* 命名空间。"""
    repo = _repo(tmp_path)
    _seed(repo)
    manager = ContextManager(repo)
    from agent_workbench.runtime.context_engine import build_context_ref, record_manifest

    base = {
        "manifest_id": "man_normal", "turn_id": "t_old", "step": 1,
        "source_message_ids": [], "source_conversation_ids": [],
        "native_session_id": "s1", "adapter_id": "pydantic_ai",
        "context_session_id": "s1", "recorded_at": "2026-12-22T00:00:00Z",
    }
    repo.harness.record_manifest(base)
    record_manifest(
        repo, turn_id="t_old", context=build_context_ref(session_id="s1"), step=901,
        source_message_ids=[], native_session_id="s1", adapter_id="context_manager_audit",
        intent_audit={"compaction": {"kind": "compaction_audit", "ok": True}},
    )
    normal = repo.harness.list_context_manifests("s1")
    assert [row["adapter_id"] for row in normal] == ["pydantic_ai"]
    assert {row["adapter_id"] for row in repo.harness.list_context_manifests("s1", include_internal=True)} == {
        "pydantic_ai", "context_manager_audit",
    }
    audits = repo.harness.list_compaction_audits("s1")
    assert len(audits) == 1 and audits[0]["adapter_id"] == "context_manager_audit"
    assert audits[0]["step"] == 901


def test_execution_pipeline_force_blocked_skips_adapter_creation(tmp_path, monkeypatch):
    """P0-4 接线：before_turn=blocked 时在 create_adapter 前抛出，绝不发起模型调用。"""
    import agent_workbench.runtime.execution_pipeline as pipeline_mod
    from agent_workbench.runtime.context_manager import ContextForceBlockedError
    from agent_workbench.runtime.execution_pipeline import ExecutionPipeline

    repo = _repo(tmp_path)
    model = _seed(repo)
    session = repo.sessions.get("s1")

    class _Host:
        def __init__(self):
            self.repo = repo
            self.event_bus = EventBus()
            self.bus = None
            self.session_id = "s1"
            self.context_manager = SimpleNamespace(
                build_pinned_block=lambda *a, **k: "",
                before_turn=lambda **kwargs: _blocked_before_turn(),
            )
            self.manager = SimpleNamespace(
                context_manager=self.context_manager, planning=None, canvas_service=None,
            )
            self.memory = None
            self.conversations = SimpleNamespace(load=lambda sid: _empty_conversation())
            self.semaphore = None
            self.memory_context_provider = None
            self.memory_authorized_provider = None
            self.memory_record_provider = None
            self.usage_record_provider = None
            self.guard_settings_provider = None
            self._side_effects = None

    async def _blocked_before_turn():
        return {"action": "blocked", "reason": "force_compaction_failed"}

    async def _empty_conversation():
        return SimpleNamespace(messages=[], new_message_index=0)

    called = {"adapter": False}

    def fake_create_adapter(*args, **kwargs):
        called["adapter"] = True
        raise AssertionError("blocked 后不得创建 adapter")

    monkeypatch.setattr(pipeline_mod, "create_adapter", fake_create_adapter)
    pipeline = ExecutionPipeline(_Host(), lifecycle=None)
    turn = SimpleNamespace(id="t_new", task_id=None)
    request = SimpleNamespace(collaboration_id=None)
    with pytest.raises(ContextForceBlockedError, match="强制保护阈值"):
        asyncio_run(pipeline.run_agent(session, model, "k", turn, request))
    assert called["adapter"] is False


def test_pinned_tool_states_preserve_uncertain_and_denied_when_external_strips_results(tmp_path, monkeypatch):
    """剥离工具结果原文 != 剥离工具状态；uncertain/denied 必须进入 pinned facts。"""
    repo = _repo(tmp_path)
    _seed(repo)
    repo.tool_calls.start(
        tool_call_id="tc_u", session_id="s1", turn_id="t_old",
        call_id="cu", tool_name="send_email", args={"path": "invoice.pdf"},
    )
    repo.tool_calls.finish(
        session_id="s1", call_id="cu", status="uncertain", error="connection reset after send",
        result_text="RAW_UNCERTAIN_TOOL_OUTPUT",
    )
    repo.tool_calls.start(
        tool_call_id="tc_d", session_id="s1", turn_id="t_old",
        call_id="cd", tool_name="delete_file", args={"path": "prod.db"},
    )
    repo.tool_calls.finish(
        session_id="s1", call_id="cd", status="denied", error="permission denied",
        result_text="RAW_DENIED_TOOL_OUTPUT",
    )
    facts = ContextManager(repo).pin_extractor.extract("s1", turn_id="t_new")
    states = {(item["tool"], item["status"]) for item in facts["tool_states"]}
    assert ("send_email", "uncertain") in states
    assert ("delete_file", "denied") in states
    block = ContextManager(repo).build_pinned_block("s1", turn_id="t_new")
    assert "未决/拒绝/失败工具状态" in block
    assert "send_email status=uncertain" in block
    assert "delete_file status=denied" in block

    repo.messages.add(
        message_id="m_user", session_id="s1", turn_id="t_old", role="user", kind="text",
        content="继续处理",
    )
    manager = ContextManager(repo)
    manager.update_settings({
        "executor": "external", "external_base_url": "https://summary.example/v1",
        "external_model": "cheap", "external_ack_full_history": True,
    })
    prompts: list[str] = []

    def capture(self, prompt: str) -> str:
        prompts.append(prompt)
        return "## Intent\nok\n## Open signals and blockers\nnone"

    monkeypatch.setattr(ExternalCompactionExecutor, "_request", capture)
    _, meta = asyncio_run(manager.summarize(manager.build_strategy(active_message=""), [], _ctx(turn_id="t_new")))
    assert meta["external_tool_results_included"] is False
    assert "RAW_UNCERTAIN_TOOL_OUTPUT" not in prompts[-1]
    assert "RAW_DENIED_TOOL_OUTPUT" not in prompts[-1]
    assert "send_email status=uncertain" in prompts[-1]
    assert "delete_file status=denied" in prompts[-1]


def test_force_blocked_maps_to_actionable_error():
    """force 阻断必须有结构化中文原因与恢复建议，避免前端只看到未知错误。"""
    from agent_workbench.runtime.context_manager import ContextForceBlockedError
    from agent_workbench.runtime.turn_lifecycle import _classify_runtime_error

    err = _classify_runtime_error(
        ContextForceBlockedError("force blocked"), SimpleNamespace(provider="deepseek", model_id="deepseek-chat"),
        session_id="s1", turn_id="t1",
    )
    assert err.category == "ContextLength"
    assert err.code == "context_force_blocked"
    assert "90%" in err.explanation_zh
    assert any("keep_messages" in s for s in err.suggestions_zh)
    assert any("直接重试" in s for s in err.suggestions_zh)


def test_cooldown_still_over_limit_error_carries_remaining_seconds_and_explanation():
    """冷却期内静默重复 toast，但本次调用返回必须带原因 + 冷却剩余秒数。"""
    from agent_workbench.runtime.context_manager import ContextForceBlockedError
    from agent_workbench.runtime.turn_lifecycle import _classify_runtime_error

    exc = ContextForceBlockedError(
        "上下文仍超过强制保护阈值，当前处于阻断冷却期（剩余约 43 秒）；本轮未调用模型",
        reason="cooldown_still_over_limit",
        retry_after_s=42.2,
        tokens=9500,
    )
    assert exc.reason == "cooldown_still_over_limit" and exc.retry_after_s == pytest.approx(42.2)
    err = _classify_runtime_error(
        exc, SimpleNamespace(provider="deepseek", model_id="deepseek-chat"),
        session_id="s1", turn_id="t2",
    )
    assert err.code == "context_force_blocked"
    assert "冷却剩余约 43 秒" in err.explanation_zh
    assert "不重复" in err.message_raw or "剩余约 43 秒" in err.message_raw
    assert "明确反馈" in err.explanation_zh


def test_static_budget_375_percent_boundary_and_documented_small_window_floor():
    """2000 窗口 25%+12.5% = 37.5% 精确成立；<2000 时 R-03 下限 500 先于比例。"""
    from agent_workbench.runtime.context_budget import memory_budget_tokens, pinned_budget_tokens

    assert memory_budget_tokens(2000) == 500
    assert pinned_budget_tokens(1000, 2000) == 250
    assert memory_budget_tokens(2000) + pinned_budget_tokens(1000, 2000) == 750  # 37.5%
    assert memory_budget_tokens(8000) + pinned_budget_tokens(1000, 8000) == 3000
    # R-03 固定下限 500 在 <2000 窗口必然超过 37.5%，这是既定口径而非漏 clamp；
    # ContextManager 自身窗口下限 8000，不受该边界影响。
    assert memory_budget_tokens(1000) == 500
    assert pinned_budget_tokens(1000, 1000) == 125
    # 名字里的 documented 必须有真实文档落点：双口径写进模块 docstring。
    import inspect
    from agent_workbench.runtime import context_budget
    source = inspect.getsource(context_budget)
    assert "1000 窗口下 37.5% 约束让位于 R-03 绝对下限 500" in source


def test_tool_states_cap_priority_and_survive_budget_truncation():
    """uncertain 单独上限 24，denied/error 共享 12；截断仍优先保 uncertain。"""
    from agent_workbench.runtime.context_manager import (
        MAX_PINNED_TOOL_STATES,
        MAX_PINNED_UNCERTAIN_STATES,
        PinExtractor,
    )

    entries = [
        {
            "tool": f"failing_tool_{i}", "status": "error", "call_id": f"e{i}",
            "turn_id": "t1", "target": "x" * 160, "error": "boom " * 40,
        }
        for i in range(20)
    ]
    entries.append({
        "tool": "delete_file", "status": "denied", "call_id": "d0",
        "turn_id": "t1", "target": "prod.db", "error": "permission denied",
    })
    entries.append({
        "tool": "send_email", "status": "uncertain", "call_id": "u0",
        "turn_id": "t1", "target": "invoice.pdf", "error": "connection reset",
    })
    selected = PinExtractor.select_tool_states(entries)
    assert len(selected) == 1 + MAX_PINNED_TOOL_STATES
    assert [item["status"] for item in selected[:2]] == ["uncertain", "denied"]
    assert all(item["status"] == "error" for item in selected[2:])
    # 同状态内新的优先（列表末尾是更新的调用）。
    newer = [
        {"tool": "old", "status": "uncertain", "call_id": "old", "turn_id": "t1", "target": "", "error": ""},
        {"tool": "new", "status": "uncertain", "call_id": "new", "turn_id": "t1", "target": "", "error": ""},
    ]
    chosen = PinExtractor.select_tool_states(newer)
    assert [item["tool"] for item in chosen] == ["new", "old"]

    # uncertain 单独放宽到 24 条，较老的 uncertain 才会被省略并明确提示人工核查。
    many_uncertain = [
        {"tool": f"send_{i}", "status": "uncertain", "call_id": f"u{i}", "turn_id": "t1",
         "target": "invoice.pdf", "error": "timeout"}
        for i in range(MAX_PINNED_UNCERTAIN_STATES + 3)
    ]
    capped = PinExtractor.select_tool_states(many_uncertain)
    assert len(capped) == MAX_PINNED_UNCERTAIN_STATES
    assert capped[0]["call_id"] == f"u{MAX_PINNED_UNCERTAIN_STATES + 2}"
    assert all(item["call_id"] != "u0" for item in capped)

    # 极小预算下必须从尾部截断，但 uncertain 已排最前，不能丢。
    rendered = PinExtractor.render(
        {
            "tool_states": selected,
            "tool_states_omitted": 11,
            "tool_states_uncertain_omitted": 2,
        },
        max_tokens=120,
    )
    assert "status=uncertain" in rendered
    assert "pinned-facts 已按 token 预算截断" in rendered
    assert "status=denied" not in rendered or "status=uncertain" in rendered
    # 正常预算下省略提示包含 uncertain 被省略时的口径。
    rendered_full = PinExtractor.render(
        {
            "tool_states": selected[:1],
            "tool_states_omitted": 11,
            "tool_states_uncertain_omitted": 2,
        },
        max_tokens=1000,
    )
    assert "2 条较早 uncertain 被省略" in rendered_full


def test_tool_states_only_collect_uncertain_denied_error(tmp_path):
    """success 不需要防重放；cancelled 主动取消也不进 pinned（有意口径）。"""
    from agent_workbench.runtime.context_manager import PinExtractor

    repo = _repo(tmp_path)
    _seed(repo)
    for call_id, status in (("ok", "success"), ("cancel", "cancelled"), ("u", "uncertain")):
        repo.tool_calls.start(
            tool_call_id=f"tc_{call_id}", session_id="s1", turn_id="t_old",
            call_id=call_id, tool_name=f"tool_{call_id}", args={"path": "a.txt"},
        )
        repo.tool_calls.finish(
            session_id="s1", call_id=call_id, status=status, error="x", result_text="r",
        )
    facts = PinExtractor(repo).extract("s1", turn_id="t_new")
    statuses = {item["status"] for item in facts["tool_states"]}
    assert statuses <= {"uncertain", "denied", "error"}
    assert "uncertain" in statuses
    assert not any(item["tool"] in ("tool_ok", "tool_cancel") for item in facts["tool_states"])


def test_auto_compaction_pause_skips_force_and_background(tmp_path, monkeypatch):
    """暂停自动压缩是止损开关：不尝试压缩、不阻断，也不挂载自动压缩策略。"""
    import agent_workbench.runtime.context_manager as cm

    repo = _repo(tmp_path)
    _seed(repo)
    metrics = RuntimeMetrics()
    manager = ContextManager(repo, metrics=metrics)
    manager.update_settings({"auto_compaction_paused": True})
    assert manager.auto_compaction_suppressed("s1") is True
    from pydantic_ai.messages import ModelRequest, UserPromptPart

    conversation = SimpleNamespace(
        messages=[ModelRequest(parts=[UserPromptPart(content="huge context")])],
        new_message_index=1,
    )
    monkeypatch.setattr(cm, "estimate_token_count", lambda messages: 9000)

    async def must_not_compact(*args, **kwargs):
        raise AssertionError("paused 时不得尝试自动压缩")

    monkeypatch.setattr(cm, "compact_now", must_not_compact)
    model_config = SimpleNamespace(context_limit=8000)
    deps = SimpleNamespace(active_user_message="")
    before = asyncio_run(manager.before_turn(
        session_id="s1", turn_id="t_new", conversation=conversation,
        model_config=model_config, api_key="k", deps=deps,
    ))
    assert before["action"] == "paused"
    after = asyncio_run(manager.after_turn(
        session_id="s1", conversation=conversation,
        model_config=model_config, api_key="k", deps=deps,
    ))
    assert after["action"] == "paused"
    assert metrics.counters.get("compaction.force_blocked_total") is None
    assert metrics.counters.get("compaction.auto_compaction_paused_total") == 2

    manager.update_settings({"auto_compaction_paused": False})
    assert manager.auto_compaction_suppressed("s1") is False
    # 冷却中同样视为抑制自动压缩。
    manager._force_cooldown_until["s1"] = 1e12
    assert manager.auto_compaction_suppressed("s1") is True


def test_agent_builder_skips_auto_compaction_when_suppressed(tmp_path, monkeypatch):
    from pydantic_ai.models.test import TestModel

    import agent_workbench.runtime.agent_builder as builder
    from agent_workbench.domain.entities import ModelConfig, Session
    from agent_workbench.tools.context import SessionDeps

    monkeypatch.setattr(builder, "build_model", lambda *a, **k: TestModel())
    session = Session(
        id="s-paused", name="t", model_config_id="m", model_snapshot={},
        workspace_path=str(tmp_path), permissions={"read": True},
    )
    model_config = ModelConfig(
        id="m", display_name="t", provider="openai", base_url="", model_id="x", context_limit=32000,
    )

    class _PausedManager:
        def get_settings(self):
            return ContextManagerSettings(auto_compaction_paused=True)

        def auto_compaction_suppressed(self, session_id):
            return True

        def build_strategy(self, **kwargs):
            raise AssertionError("suppressed 时不得构建自动压缩策略")

    deps = SessionDeps(
        session_id="s-paused", session_name="t", workspace_root=tmp_path,
        permissions={"read": True}, attachments_dir=tmp_path,
        context_manager=_PausedManager(), active_user_message="continue",
    )
    agent = builder.build_agent(session, model_config, "k", deps)
    assert agent is not None
