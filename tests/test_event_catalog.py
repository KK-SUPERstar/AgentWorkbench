from __future__ import annotations

import ast
from pathlib import Path

import pytest

from agent_workbench.events.catalog import (
    CATALOG,
    CRITICAL_KINDS,
    OBSERVABLE_KINDS,
    is_critical,
    is_registered,
    spec_for,
    unregistered,
)
from agent_workbench.runtime.events import EventBus
from agent_workbench.storage.event_log import EVENT_JOURNAL_KINDS

SRC = Path(__file__).resolve().parents[1] / "src" / "agent_workbench"

#: R1 冻结口径：持久化集合不得悄悄扩大或缩小（H1 的 16 个控制面事件）。
LEGACY_CRITICAL = {
    "session_status",
    "turn_started",
    "turn_finished",
    "delivery",
    "collaboration",
    "tool_call",
    "tool_result",
    "task",
    "subscription",
    "subscription_blocked",
    "session_connection",
    "turn_verification",
    "session_workspace_changed",
    "session_permission_granted",
    "session_permission_revoked",
    "workspace_required",
    # 多 Agent 群组会话：群组状态迁移属于控制面，必须先落库再分发。
    "group",
    # Phase 1a 权限申请/审批控制面事件：审批链必须落库后再分发。
    "permission.requested",
    "permission.granted",
    "permission.denied",
    "permission.escalated",
    "permission.expired",
    "permission.revoked",
}

#: 唯一的动态 emit 点：索引协调器按 phase 分发四种 harness 事件。
DYNAMIC_EMIT_ALLOWED = {
    ("runtime/index_builder.py", "_emit"),
    # A08 事务事件箱：事件类型由落库的业务行决定，无法静态登记（见 scripts/check_boundaries.py 同一条豁免）。
    ("runtime/outbox.py", "drain_outbox"),
    # 双层规划 + 事件级同步：kind 在 _emit 内按 PLAN_EVENT_KINDS / STAGE_EVENT_KINDS 白名单校验。
    ("runtime/task_planning.py", "_emit"),
}


def _emit_sites() -> tuple[set[str], list[str], list[str]]:
    literal: set[str] = set()
    dynamic: list[str] = []
    unknown: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))

        class Visitor(ast.NodeVisitor):
            def __init__(self) -> None:
                self.stack: list[str] = []

            def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
                self.stack.append(node.name)
                self.generic_visit(node)
                self.stack.pop()

            visit_AsyncFunctionDef = visit_FunctionDef

            def visit_Call(self, node: ast.Call) -> None:
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else (
                    func.id if isinstance(func, ast.Name) else ""
                )
                if name == "emit" and node.args:
                    arg = node.args[0]
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        literal.add(arg.value)
                        if arg.value not in CATALOG:
                            unknown.append(f"{rel}:{node.lineno} {arg.value}")
                    else:
                        caller = ".".join(self.stack) or "<module>"
                        if (rel, caller) not in DYNAMIC_EMIT_ALLOWED:
                            dynamic.append(f"{rel}:{node.lineno} caller={caller}")
                self.generic_visit(node)

        Visitor().visit(tree)
    return literal, sorted(dynamic), sorted(unknown)


def test_catalog_is_consistent():
    assert len(CATALOG) >= 40
    assert all(spec.kind == key for key, spec in CATALOG.items())
    assert not (CRITICAL_KINDS & OBSERVABLE_KINDS)
    assert CRITICAL_KINDS | OBSERVABLE_KINDS == set(CATALOG)


def test_critical_set_matches_h1_journal_contract():
    # 单一事实源搬进 catalog 之后，持久化集合必须与 H1 完全一致
    assert CRITICAL_KINDS == LEGACY_CRITICAL
    assert EVENT_JOURNAL_KINDS == CRITICAL_KINDS


def test_every_emit_site_is_registered():
    literal, dynamic, unknown = _emit_sites()
    assert literal, "AST 扫描没有找到任何 emit 调用，扫描器可能失效"
    assert unknown == [], f"未登记的事件：{unknown}"
    assert dynamic == [], f"未获准的动态 emit：{dynamic}"


def test_all_dynamic_kinds_are_documented():
    # 索引协调器动态发出的四种 kind 必须在目录里
    for kind in (
        "harness_index_started",
        "harness_index_progress",
        "harness_index_completed",
        "harness_index_failed",
    ):
        assert is_registered(kind)
        assert not is_critical(kind), "索引进度属于可丢的观测事件"


def test_outbox_dynamic_kinds_are_registered():
    """A08：事件箱重发的事件类型必须在目录里（动态 kind 也要可查）。"""
    _, _dynamic, unknown = _emit_sites()
    assert unknown == []
    # 目前事件箱只落库群组生命周期事件。
    assert is_registered("group")


def test_helpers():
    assert is_registered("turn_finished")
    assert is_critical("turn_finished")
    assert spec_for("turn_finished").category == "turn"
    assert spec_for("nope") is None
    assert unregistered(["turn_finished", "nope", "nope2"]) == ["nope", "nope2"]


class _FailingJournal:
    def __init__(self, accepts: bool) -> None:
        self._accepts = accepts
        self.calls = 0

    def accepts(self, kind: str) -> bool:
        return self._accepts

    def append(self, **kwargs):  # noqa: ANN003
        self.calls += 1
        raise RuntimeError("journal down")


class _RecordingJournal:
    def __init__(self) -> None:
        self.kinds: list[str] = []

    def accepts(self, kind: str) -> bool:
        return kind in CRITICAL_KINDS

    def append(self, **kwargs):  # noqa: ANN003
        self.kinds.append(kwargs["kind"])
        return len(self.kinds)


def test_critical_event_is_not_dispatched_when_journal_fails():
    bus = EventBus()
    bus.set_journal(_FailingJournal(accepts=True))
    seen: list[str] = []
    bus.subscribe(lambda event: seen.append(event.kind))

    bus.emit("turn_finished", "sess_x", status="completed")

    assert seen == [], "关键事件在落库失败后不得分发"
    assert bus._journal.calls == 1  # noqa: SLF001 - 断言确实尝试过持久化


def test_observable_event_survives_journal_failure():
    bus = EventBus()
    bus.set_journal(_FailingJournal(accepts=False))
    seen: list[str] = []
    bus.subscribe(lambda event: seen.append(event.kind))

    bus.emit("assistant_delta", "sess_x", text="hi")

    assert seen == ["assistant_delta"], "观测事件落库失败仍应分发"


def test_critical_event_is_journaled_before_dispatch():
    bus = EventBus()
    journal = _RecordingJournal()
    bus.set_journal(journal)
    order: list[str] = []
    bus.subscribe(lambda event: order.append(f"dispatch:{event.kind}:seq={event.seq}"))

    bus.emit("tool_call", "sess_x", tool_name="read_file")

    assert journal.kinds == ["tool_call"]
    assert order == ["dispatch:tool_call:seq=1"], "必须先拿到 seq 再分发"


def test_emit_accepts_payload_keys_matching_envelope_fields():
    bus = EventBus()
    seen = []
    bus.subscribe(seen.append)

    bus.emit(
        "codex_approval", "sess_envelope",
        event_id="evt_fixed", kind="file_change",
        session_id="sess_payload", summary="ok",
    )

    assert len(seen) == 1
    event = seen[0]
    assert event.kind == "codex_approval"
    assert event.session_id == "sess_envelope"
    assert event.event_id == "evt_fixed"
    assert event.data["kind"] == "file_change"
    assert event.data["session_id"] == "sess_payload"
    assert "event_id" not in event.data
    assert event.data["summary"] == "ok"


def test_duplicate_kind_registration_is_impossible():
    from agent_workbench.events.catalog import _SPECS

    kinds = [spec.kind for spec in CATALOG.values()]
    assert len(kinds) == len(set(kinds))
    # F-12：登记源本身不得有重复项（重复会让 catalog 长度与 _SPECS 不一致）。
    assert len(_SPECS) == len(CATALOG)
    spec_kinds = [spec.kind for spec in _SPECS]
    assert len(spec_kinds) == len(set(spec_kinds))


@pytest.mark.parametrize("kind", ["session_status", "turn_started", "delivery", "workspace_required"])
def test_critical_kinds_have_recovery_semantics(kind: str):
    spec = spec_for(kind)
    assert spec is not None and spec.critical
    assert spec.recovery and spec.recovery != "none"
