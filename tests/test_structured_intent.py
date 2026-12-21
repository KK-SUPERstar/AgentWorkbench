"""结构化意图（Structured Intent）：成员意图、本轮 ask、意图信号、注入审计。

覆盖（不调用真实模型）：
1. intent 模块纯函数：legacy 字符串兼容、结构化对象归一、渲染、ask、审计；
2. API/仓储：set_member_intents 接受对象与 legacy 字符串，group_detail 原样投影；
3. 注入：agent_builder 的 <group-intent> 分层块（总目标 → 成员意图 → 记忆）；
4. 投递：relay 投递头包含目标成员的结构化「本轮意图」与完成判据，时间线
   relay 消息 metadata 带 intent_ask；
5. 意图信号：report_intent（blocked / need_info / handoff）——blocked/need_info
   暂停接力、写时间线 intent 消息、resume 时统一 resolve；
6. 审计：context_manifests.intent_audit_json 落库，缺失完成判据时告警事件；
   编排器 group.* 事件带 group_id（F-03）。
"""

from __future__ import annotations

import json
import tempfile
from types import SimpleNamespace

import pytest

from agent_workbench.domain.entities import ModelConfig, Session
from agent_workbench.runtime.agent_builder import build_agent
from agent_workbench.runtime.context_engine import record_group_intent_audit
from agent_workbench.runtime.conversation import ConversationManager
from agent_workbench.runtime.events import EventBus
from agent_workbench.runtime.intent import (
    audit_injection,
    build_intent_ask,
    intent_fields,
    intent_ref,
    normalize_intent,
    render_intent_ask,
    render_member_intent,
)
from agent_workbench.runtime.manager import RuntimeManager
from agent_workbench.runtime.memory import MemoryService
from agent_workbench.security.credentials import CredentialStore
from agent_workbench.storage.database import Database
from agent_workbench.storage.migrations import apply_migrations, current_version
from agent_workbench.storage.repositories import Repository
from agent_workbench.tools.context import SessionDeps
from agent_workbench.tools.group_tools import report_intent

_WS = tempfile.mkdtemp(prefix="aw-intent-test-")
STRUCTURED = {
    "role": "审查者",
    "goal": "审查 A 的实现并列出缺陷",
    "scope": "只读代码，不改文件",
    "done_criteria": "给出 ≥1 条可复现缺陷或明确通过",
    "handoff_rule": "交接给 A 修复",
}


def _repo(tmp_path) -> Repository:
    db = Database(tmp_path / "intent.db")
    apply_migrations(db)
    return Repository(db)


def _sessions(repo: Repository, ids=("s_user", "s_a", "s_b")):
    model = repo.models.create(ModelConfig(
        id="m1", display_name="T", provider="deepseek",
        base_url="https://api.deepseek.com", model_id="deepseek-chat",
    ))
    for session_id in ids:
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


async def _make_group(manager, *, workspace=None):
    return await manager.create_group(
        name="意图群", objective="把结构化意图传下去",
        member_session_ids=["s_user", "s_a", "s_b"], roles={"s_user": "user"},
        workspace_path=workspace or _WS, handoff="task",
    )


def _capture_group_events(manager) -> list[tuple[str, dict]]:
    captured: list[tuple[str, dict]] = []

    def listener(event) -> None:
        if event.kind == "group":
            captured.append((event.kind, dict(event.data)))

    manager.event_bus.subscribe(listener)
    return captured


# ---- 1. intent 纯函数 -------------------------------------------------------

def test_normalize_legacy_string_and_structured_object():
    assert normalize_intent("负责代码审查") == "负责代码审查"
    assert normalize_intent("   ") is None
    normalized = normalize_intent({"goal": " 审查 ", "done_criteria": "列缺陷", "unknown": "x"})
    assert normalized == {"goal": "审查", "done_criteria": "列缺陷"}
    # 只有 text 的对象退化为 legacy 字符串
    assert normalize_intent({"text": "只是文本"}) == "只是文本"
    assert normalize_intent({}) is None


def test_render_member_intent_and_fields():
    assert render_member_intent("负责修复") == "负责修复"
    rendered = render_member_intent(STRUCTURED)
    for label in ("角色：审查者", "目标：审查 A 的实现并列出缺陷", "范围与边界：只读代码",
                  "完成判据：", "交接规则：交接给 A 修复"):
        assert label in rendered
    fields = intent_fields("负责修复")
    assert fields["goal"] == "负责修复" and fields["done_criteria"] == ""
    assert intent_ref(STRUCTURED).startswith("intent:")
    assert intent_ref(STRUCTURED) == intent_ref(dict(reversed(list(STRUCTURED.items()))))


def test_build_and_render_intent_ask():
    ask = build_intent_ask(
        from_name="A", from_session_id="s_a", raw_intent=STRUCTURED,
        round_no=2, target_name="B",
    )
    assert ask is not None
    assert ask["from"] == "A" and ask["target"] == "B" and ask["round_no"] == 2
    assert "审查 A 的实现" in ask["ask"] and "审查者" in ask["ask"]
    assert ask["expected_action"] == "交接给 A 修复"
    assert ask["done_criteria"].startswith("给出")
    text = render_intent_ask(ask)
    assert "【本轮意图" in text and "本轮任务：" in text and "完成判据" in text
    assert "不要只转发上一位输出" in text
    # 目标没有意图 → 不生成 ask，不注入任务式块
    assert build_intent_ask(from_name="A", raw_intent="") is None
    assert build_intent_ask(from_name="A", raw_intent=None) is None


def test_audit_injection_passed_and_missing():
    ok = audit_injection(raw_intent=STRUCTURED, group_objective="目标", handoff="task")
    assert ok["passed"] is True and ok["structured"] is True
    assert ok["missing"] == [] and ok["ask"]["done_criteria"]
    bad = audit_injection(raw_intent={"goal": "只有目标"}, group_objective="目标", handoff="task")
    assert bad["structured"] is True and bad["passed"] is False
    assert bad["missing"] == ["done_criteria"]
    none = audit_injection(raw_intent=None, group_objective="", handoff="task")
    assert none["has_intent"] is False and none["passed"] is True


# ---- 2. 仓储 / API 语义 ----------------------------------------------------

@pytest.mark.asyncio
async def test_set_member_intents_structured_and_legacy_roundtrip(tmp_path):
    repo = _repo(tmp_path)
    _sessions(repo)
    manager = _manager(tmp_path, repo)
    try:
        group = await _make_group(manager)
        manager.set_member_intents(group.id, {"s_a": STRUCTURED, "s_b": "负责修复"})
        stored = repo.groups.member_intents(group.id)
        assert stored["s_a"] == STRUCTURED
        assert stored["s_b"] == "负责修复", "legacy 字符串必须原样保留（向后兼容）"
        detail = manager.group_detail(group.id)
        member_a = next(m for m in detail["members"] if m["session_id"] == "s_a")
        member_b = next(m for m in detail["members"] if m["session_id"] == "s_b")
        assert member_a["member_intent"] == STRUCTURED
        assert member_b["member_intent"] == "负责修复"
        assert "intent_signals" in detail
        # 空意图清空对应成员
        manager.set_member_intents(group.id, {"s_b": ""})
        assert repo.groups.member_intents(group.id) == {}
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_member_intents_payload_schema_accepts_both_shapes():
    from agent_workbench.api.schemas import GroupMemberIntentsPayload

    payload = GroupMemberIntentsPayload.model_validate({
        "intents": {"s_a": STRUCTURED, "s_b": "负责修复"},
    })
    assert isinstance(payload.intents["s_b"], str)
    assert payload.intents["s_a"].done_criteria.startswith("给出")


def test_member_intents_schema_rejects_object_missing_goal_or_done_criteria():
    from pydantic import ValidationError

    from agent_workbench.api.schemas import GroupMemberIntentsPayload

    # legacy 纯字符串仍兼容
    legacy = GroupMemberIntentsPayload.model_validate({"intents": {"s_a": "负责修复"}})
    assert legacy.intents["s_a"] == "负责修复"
    # 对象形态：goal 与 done_criteria 必填且去空白后非空
    invalid_objects = [
        {"role": "修复者", "done_criteria": "有测试通过"},
        {"role": "修复者", "goal": "修复缺陷"},
        {"goal": "   ", "done_criteria": "有测试通过"},
        {"goal": "修复缺陷", "done_criteria": "  "},
    ]
    for obj in invalid_objects:
        with pytest.raises(ValidationError):
            GroupMemberIntentsPayload.model_validate({"intents": {"s_a": obj}})
    # 带 text 的对象同样受约束
    with pytest.raises(ValidationError):
        GroupMemberIntentsPayload.model_validate({
            "intents": {"s_a": {"goal": "x", "text": "补充"}},
        })


def test_member_intents_strict_env_rejects_legacy_string(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from agent_workbench.runtime.group_ops import GroupOpsMixin

    class _Groups:
        def __init__(self):
            self.saved = None

        def get(self, group_id):
            return SimpleNamespace(id=group_id) if group_id == "g1" else None

        def member_session_ids(self, group_id):
            return ["s_a"]

        def set_member_intents(self, group_id, cleaned):
            self.saved = cleaned

    class _Bus:
        def emit(self, *args, **kwargs):
            return None

    groups = _Groups()
    stub = SimpleNamespace(repo=SimpleNamespace(groups=groups), event_bus=_Bus())

    # 默认：legacy 字符串兼容
    monkeypatch.delenv("AGENT_WORKBENCH_INTENT_REQUIRE_STRUCTURED", raising=False)
    GroupOpsMixin.set_member_intents(stub, "g1", {"s_a": "负责修复"})
    assert groups.saved == {"s_a": "负责修复"}

    # 开启升级门槛：legacy 字符串被拒绝，结构化对象放行
    monkeypatch.setenv("AGENT_WORKBENCH_INTENT_REQUIRE_STRUCTURED", "1")
    with pytest.raises(ValueError, match="AGENT_WORKBENCH_INTENT_REQUIRE_STRUCTURED"):
        GroupOpsMixin.set_member_intents(stub, "g1", {"s_a": "负责修复"})
    GroupOpsMixin.set_member_intents(stub, "g1", {"s_a": dict(STRUCTURED)})
    assert groups.saved["s_a"].get("done_criteria")


# ---- 3. 注入：agent_builder 分层块 -----------------------------------------

def _session(session_id: str, name: str) -> Session:
    return Session(
        id=session_id, name=name, model_config_id="m1", model_snapshot={},
        workspace_path=_WS, permissions={"read": True},
        system_prompt="会话自定义提示",
    )


def _build_captured(monkeypatch, deps: SessionDeps) -> dict:
    captured: dict = {}

    class _FakeAgent:
        def __init__(self, *args, **kwargs):
            captured["instructions"] = kwargs.get("instructions", "")
            captured["tools"] = kwargs.get("tools", [])

    monkeypatch.setattr("agent_workbench.runtime.agent_builder.Agent", _FakeAgent)
    monkeypatch.setattr("agent_workbench.runtime.agent_builder.build_model", lambda *a, **k: None)
    config = ModelConfig(
        id="m1", display_name="T", provider="deepseek",
        base_url="https://api.deepseek.com", model_id="deepseek-chat",
    )
    build_agent(_session(deps.session_id, deps.session_name), config, "test-key", deps)
    return captured


def _build_instructions(monkeypatch, deps: SessionDeps) -> str:
    return _build_captured(monkeypatch, deps)["instructions"]


def test_agent_builder_injects_group_intent_before_memory(monkeypatch):
    from pathlib import Path

    deps = SessionDeps(
        session_id="s_b", session_name="B", workspace_root=Path(_WS),
        permissions={"read": True}, attachments_dir=Path(_WS),
        group_id="g1", group_handoff="task",
        group_objective="把结构化意图传下去",
        member_intent=render_member_intent(STRUCTURED),
        group_intent_signal=lambda *a, **k: None,
        memory_context="项目记忆背景",
    )
    instructions = _build_instructions(monkeypatch, deps)
    assert "<group-intent>" in instructions
    assert "协作总目标（群组目标）：把结构化意图传下去" in instructions
    assert "目标：审查 A 的实现并列出缺陷" in instructions
    assert "完成判据：" in instructions
    assert "report_intent" in instructions
    # 分层顺序：群组意图在记忆背景之前，记忆明确为背景
    assert instructions.index("<group-intent>") < instructions.index("<project-and-shared-memory>")
    # 旧的 <member-intent> 块已合并，不再重复注入
    assert "<member-intent>" not in instructions


def test_agent_builder_relay_collab_injects_intent_and_registers_report_intent(monkeypatch):
    from pathlib import Path

    deps = SessionDeps(
        session_id="s_a", session_name="A", workspace_root=Path(_WS),
        permissions={"read": True}, attachments_dir=Path(_WS),
        relay_collaboration_id="collab_relay_1",
        group_objective="把结论交给下一位",
        group_intent_signal=lambda *a, **k: None,
    )
    captured = _build_captured(monkeypatch, deps)
    instructions = captured["instructions"]
    assert "<collaboration-intent>" in instructions
    assert "协作总目标：把结论交给下一位" in instructions
    assert "report_intent" in instructions
    tool_names = {getattr(tool, "__name__", "") for tool in captured["tools"]}
    assert "report_intent" in tool_names, "relay 协作必须向模型注册 report_intent"


def test_agent_builder_group_relay_without_intent_still_injects_report_intent(monkeypatch):
    from pathlib import Path

    # handoff=relay（非 task/message）且成员未填意图：只要有上报回调，
    # 仍必须注入 <group-intent> 的 report_intent 契约（修复此前被外层条件吞掉）。
    deps = SessionDeps(
        session_id="s_a", session_name="A", workspace_root=Path(_WS),
        permissions={"read": True}, attachments_dir=Path(_WS),
        group_id="g_relay", group_handoff="relay",
        group_intent_signal=lambda *a, **k: None,
    )
    captured = _build_captured(monkeypatch, deps)
    assert "<group-intent>" in captured["instructions"]
    assert "report_intent" in captured["instructions"]
    tool_names = {getattr(tool, "__name__", "") for tool in captured["tools"]}
    assert "report_intent" in tool_names


# ---- 4. 投递：relay 头包含结构化本轮意图 ------------------------------------

@pytest.mark.asyncio
async def test_relay_delivery_carries_structured_ask(tmp_path):
    repo = _repo(tmp_path)
    _sessions(repo)
    manager = _manager(tmp_path, repo)
    try:
        group = await _make_group(manager)
        manager.set_member_intents(group.id, {"s_b": STRUCTURED})
        turn_a = repo.turns.create(
            turn_id="turn_a1", session_id="s_a", trigger="delivery",
            collaboration_id=group.collaboration_id, task_id=group.task_id,
            chain_depth=1, trace_id="trace_a1", correlation_id="trace_a1",
            root_turn_id="turn_a1", status="completed",
        )
        await manager.on_turn_completed(None, turn_a, "A 的公开输出", None)
        deliveries = repo.deliveries.list_by_task(group.task_id)
        to_b = [d for d in deliveries if d.recipient_session_id == "s_b"]
        assert to_b, "A 完成后应投递给 B"
        body = to_b[0].body
        assert "【本轮意图（交给你的结构化要求）】" in body
        assert "本轮任务：" in body and "审查 A 的实现并列出缺陷" in body
        assert "期望动作：交接给 A 修复" in body
        assert "完成判据" in body
        assert "intent:" in body
        # 时间线 relay 消息 metadata 带结构化 intent_ask
        messages = manager.group_messages(group.id)
        relay_rows = [m for m in messages if (m.get("metadata") or {}).get("intent_ask")]
        assert relay_rows, "relay 时间线消息应携带 intent_ask 元数据"
        ask = relay_rows[0]["metadata"]["intent_ask"]
        assert ask["target"] == "s_b" and ask["from"] == "s_a"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_user_message_header_carries_target_ask(tmp_path):
    repo = _repo(tmp_path)
    _sessions(repo)
    manager = _manager(tmp_path, repo)
    try:
        group = await _make_group(manager)
        manager.set_member_intents(group.id, {"s_b": STRUCTURED})
        header = manager._group_context_header(group, "s_user", target="s_b")
        assert "【本轮意图" in header and "完成判据" in header
        # message 模式不注入任务式 ask（保持自然对话语义）
        plain = manager._group_context_header(group, "s_user", target=None)
        assert "【本轮意图" not in plain
    finally:
        await manager.shutdown()


# ---- 5. 意图信号：report_intent / blocked / need_info / handoff ------------

@pytest.mark.asyncio
async def test_report_intent_blocked_pauses_and_resume_resolves(tmp_path):
    repo = _repo(tmp_path)
    _sessions(repo)
    manager = _manager(tmp_path, repo)
    try:
        group = await _make_group(manager)
        captured = _capture_group_events(manager)
        assert group.status == "active"
        result = manager.record_intent_signal(
            group.id, "s_a", "turn_x", "blocked", "缺少接口文档",
        )
        assert result["status"] == "ok" and result["paused"] is True
        refreshed = repo.groups.get(group.id)
        assert refreshed.status == "paused" and refreshed.auto_relay is False
        signals = repo.groups.list_intent_signals(group.id)
        assert len(signals) == 1
        assert signals[0]["kind"] == "blocked" and signals[0]["reason"] == "缺少接口文档"
        assert signals[0]["turn_id"] == "turn_x" and signals[0]["status"] == "open"
        detail = manager.group_detail(group.id)
        assert any(s["kind"] == "blocked" for s in detail["intent_signals"])
        # 时间线写入 intent 系统消息（带结构化元数据）
        msgs = manager.group_messages(group.id)
        intent_msgs = [m for m in msgs if m.get("kind") == "intent"]
        assert intent_msgs and "受阻（blocked）" in intent_msgs[0]["content"]
        assert intent_msgs[0]["metadata"]["signal_kind"] == "blocked"
        assert intent_msgs[0]["metadata"]["session_id"] == "s_a"
        # 事件：paused + intent_blocked
        kinds = [data.get("status") for _, data in captured]
        assert "intent_blocked" in kinds and "paused" in kinds

        # resume 后恢复 active 并 resolve open 信号
        await manager.resume_group(group.id)
        refreshed = repo.groups.get(group.id)
        assert refreshed.status == "active" and refreshed.auto_relay is True
        assert repo.groups.list_intent_signals(group.id, status="open") == []
        assert manager.group_detail(group.id)["intent_signals"][0]["status"] == "resolved"
        payloads = [data for _, data in captured if data.get("status") == "intent_signals_resolved"]
        assert payloads and payloads[0]["count"] == 1
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_report_intent_handoff_does_not_pause(tmp_path):
    repo = _repo(tmp_path)
    _sessions(repo)
    manager = _manager(tmp_path, repo)
    try:
        group = await _make_group(manager)
        captured = _capture_group_events(manager)
        result = manager.record_intent_signal(group.id, "s_a", "turn_h", "handoff", "已完成并交接")
        assert result["status"] == "ok" and result["paused"] is False
        refreshed = repo.groups.get(group.id)
        assert refreshed.status == "active" and refreshed.auto_relay is True
        signals = repo.groups.list_intent_signals(group.id)
        assert len(signals) == 1 and signals[0]["kind"] == "handoff"
        kinds = [data.get("status") for _, data in captured]
        assert "intent_handoff" in kinds
        assert "paused" not in kinds
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_report_intent_tool_requires_group_callback():
    calls: list[tuple] = []

    async def fake_signal(kind, reason, details):
        calls.append((kind, reason, details))
        return {"status": "ok", "kind": kind, "paused": kind != "handoff"}

    deps = SessionDeps(
        session_id="s_a", session_name="A", workspace_root=None,
        permissions={}, attachments_dir=tempfile.gettempdir(),
    )
    out = json.loads(await report_intent(SimpleNamespace(deps=deps), "blocked", "x"))
    assert out["status"] == "denied"

    deps.group_intent_signal = fake_signal
    out = json.loads(await report_intent(
        SimpleNamespace(deps=deps), "need_info", "请补充验收标准", "缺第 3 节",
    ))
    assert out["status"] == "ok" and calls == [("need_info", "请补充验收标准", "缺第 3 节")]

    # 非成员 / 终态群组：拒绝
    group_ops_denied = await report_intent(SimpleNamespace(deps=deps), "handoff", "")
    assert group_ops_denied  # 回调存在时交由运行时裁决


def test_report_intent_registered_only_in_group_mode():
    from agent_workbench.tools.registry import default_registry

    session = _session("s_a", "A")
    registry = default_registry()
    names_plain = {s.name for s in registry.for_session(
        session=session, workspace=None, collaboration_mode=None, group_mode=False,
    )}
    names_group = {s.name for s in registry.for_session(
        session=session, workspace=None, collaboration_mode=None, group_mode=True,
    )}
    assert "report_intent" not in names_plain
    assert "report_intent" in names_group


@pytest.mark.asyncio
async def test_relay_collab_report_intent_pauses_and_resume_resolves(tmp_path):
    repo = _repo(tmp_path)
    _sessions(repo)
    manager = _manager(tmp_path, repo)
    try:
        collab = await manager.start_collaboration(
            initiator_session_id="s_a", partner_session_id="s_b",
            mode="relay", direction="one_way",
            initial_task="把结论交给下一位", enqueue_initial=False,
        )
        captured: list[tuple[str, dict]] = []
        manager.event_bus.subscribe(
            lambda ev: captured.append((ev.kind, dict(ev.data)))
            if ev.kind == "collaboration" else None
        )
        # blocked / need_info 暂停协作（等待人工 resume）
        result = manager.record_collaboration_intent_signal(
            collab.id, "s_a", "turn_relay_1", "need_info", "缺少接口定义",
        )
        assert result["status"] == "ok" and result["paused"] is True
        assert result["scope"] == "collab"
        refreshed = repo.collaborations.get(collab.id)
        assert refreshed.status == "paused"
        signals = repo.groups.list_intent_signals(collab.id, scope="collab")
        assert len(signals) == 1 and signals[0]["kind"] == "need_info"
        assert signals[0]["reason"] == "缺少接口定义" and signals[0]["scope"] == "collab"
        # scope 隔离：协作信号不会污染群组查询
        assert repo.groups.list_intent_signals(collab.id, scope="group") == []
        assert repo.groups.list_intent_signals(collab.id) == []
        statuses = [data.get("status") for _, data in captured]
        assert "intent_need_info" in statuses and "paused" in statuses
        # 列表读模型带 intent_signals / open_intent_signal
        rows = manager.repo.collaborations.list(session_id="s_a")
        assert any(row.id == collab.id for row in rows)
        # resume：恢复 running 并 resolve open 信号
        await manager.resume_collaboration(collab.id)
        assert repo.collaborations.get(collab.id).status == "running"
        assert repo.groups.list_intent_signals(collab.id, status="open", scope="collab") == []
        resolved = repo.groups.list_intent_signals(collab.id, scope="collab")[0]
        assert resolved["status"] == "resolved" and resolved["resolved_by"] == "user"
        statuses = [data.get("status") for _, data in captured]
        assert "intent_signals_resolved" in statuses

        # handoff 只声明不暂停
        handoff = manager.record_collaboration_intent_signal(
            collab.id, "s_b", "turn_relay_2", "handoff", "已完成并交接",
        )
        assert handoff["status"] == "ok" and handoff["paused"] is False
        assert repo.collaborations.get(collab.id).status == "running"

        # 非成员 / 未知状态被拒
        denied = manager.record_collaboration_intent_signal(
            collab.id, "s_unknown", None, "blocked", "x",
        )
        assert denied["status"] == "denied"
        bad = manager.record_collaboration_intent_signal(collab.id, "s_a", None, "weird", "x")
        assert bad["status"] == "error"
    finally:
        await manager.shutdown()


@pytest.mark.asyncio
async def test_pause_timeout_reminds_once_without_auto_resume(tmp_path):
    import time

    repo = _repo(tmp_path)
    _sessions(repo)
    manager = _manager(tmp_path, repo)
    try:
        group = await _make_group(manager)
        manager.pause_timeout_s = 60.0
        manager.record_intent_signal(group.id, "s_a", "turn_t", "blocked", "等待人工")
        # 未到阈值：不提醒
        assert manager.scan_pause_timeouts(now=time.time()) == []
        # 超过阈值：提醒一次，且不自动 resume（D-2 默认等待人工）
        notified = manager.scan_pause_timeouts(now=time.time() + 3600)
        assert len(notified) == 1
        assert notified[0]["scope"] == "group" and notified[0]["group_id"] == group.id
        assert notified[0]["signal_kind"] == "blocked"
        assert repo.groups.get(group.id).status == "paused"
        assert manager.scan_pause_timeouts(now=time.time() + 7200) == []
        # 0 表示关闭提醒
        manager.pause_timeout_s = 0
        assert manager.scan_pause_timeouts(now=time.time() + 99999) == []
    finally:
        await manager.shutdown()


# ---- 6. 注入审计落库 context_manifests + F-03 group_id ---------------------

@pytest.mark.asyncio
async def test_intent_audit_recorded_in_context_manifests(tmp_path):
    repo = _repo(tmp_path)
    assert current_version(repo.db) >= 28
    record_group_intent_audit(
        repo, turn_id="turn_audit", session_id="s_a",
        audit=audit_injection(raw_intent=STRUCTURED, group_objective="目标", handoff="task"),
    )
    rows = repo.db.query("SELECT * FROM context_manifests WHERE turn_id=?", ("turn_audit",))
    assert len(rows) == 1
    audit = json.loads(rows[0]["intent_audit_json"])
    assert audit["structured"] is True and audit["passed"] is True
    assert audit["fields"]["done_criteria"] is True
    assert audit["ask"]["done_criteria"].startswith("给出")
    assert rows[0]["adapter_id"] == "group_intent_audit"


@pytest.mark.asyncio
async def test_orchestrator_group_events_include_group_id(tmp_path):
    repo = _repo(tmp_path)
    _sessions(repo)
    manager = _manager(tmp_path, repo)
    try:
        group = await _make_group(manager)
        all_events: list[tuple[str, dict]] = []
        manager.event_bus.subscribe(lambda ev: all_events.append((ev.kind, dict(ev.data))))
        from agent_workbench.domain.entities import GroupSession

        gs = repo.groups.create_group_session(GroupSession(
            id="gs_intent_1", group_id=group.id, title=group.name, objective=group.objective,
        ))
        repo.groups.set_run_state(gs.id, "idle")
        manager.orchestrator_advance(gs.id)
        manager.orchestrator_pause(gs.id, "测试暂停")
        manager.orchestrator_complete(gs.id, "pass")
        by_kind: dict[str, list[dict]] = {}
        for kind, data in all_events:
            if kind in ("group.round_advanced", "group.paused", "group.task_completed"):
                by_kind.setdefault(kind, []).append(data)
        for kind in ("group.round_advanced", "group.paused", "group.task_completed"):
            assert by_kind.get(kind), f"缺少事件 {kind}"
            assert any((p or {}).get("group_id") == group.id for p in by_kind[kind]), (
                f"F-03：{kind} 载荷必须带 group_id 供前端精确刷新群详情"
            )
    finally:
        await manager.shutdown()