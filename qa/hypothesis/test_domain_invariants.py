"""Hypothesis：领域不变量（状态机 / 预算 / 守卫 / 副作用 / 代码图谱）。

这些是不依赖网络的纯逻辑性质测试，跑得极快，用于在每次回归时先锁定
"业务规则本身没有被改动"。
"""

from __future__ import annotations

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from agent_workbench.domain.enums import (
    CollaborationStatus,
    DeliveryStatus,
    SessionStatus,
    TurnStatus,
)
from agent_workbench.domain.state_machines import (
    ENTITIES,
    TRANSITIONS,
    check_transition,
    warn_transition,
)
from agent_workbench.runtime.budget import (
    BUDGET_KEYS,
    TaskBudgetService,
    clear_budget_limits,
    raise_budget_limits,
)
from agent_workbench.runtime.guard import ExecutionGuard, GuardConfig
from agent_workbench.runtime.side_effects import (
    LOCAL_CACHE,
    READ_ONLY,
    SERVER_IDEMPOTENT,
    UNCERTAIN_ONLY,
    canonical_args,
    is_read_only_command,
    make_key,
    policy_for,
    scope_for,
)

ID = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789_", min_size=1, max_size=12)
STATE = st.sampled_from(sorted({s for table in TRANSITIONS.values() for s in table}
                              | {t for table in TRANSITIONS.values() for allowed in table.values() for t in allowed}))


# --------------------------------------------------------------- 状态机
@given(entity=st.sampled_from(sorted(ENTITIES)), state=STATE)
def test_self_transition_is_always_legal(entity: str, state: str) -> None:
    """幂等重写（before == after）永远合法，与表内容无关。"""
    assert check_transition(entity, state, state) is None


@pytest.mark.parametrize("entity", sorted(ENTITIES))
def test_transition_table_is_closed(entity: str) -> None:
    """表中声明的每个目标状态都必须是该实体的已知状态（穷举，不抽样）。"""
    table = TRANSITIONS[entity]
    unknown = [
        (state, target)
        for state, targets in table.items()
        for target in targets
        if target not in table
    ]
    assert not unknown, f"{entity}: 声明了未知目标状态 {unknown}"


@pytest.mark.parametrize("entity,enum", [
    ("session", SessionStatus),
    ("turn", TurnStatus),
    ("delivery", DeliveryStatus),
    ("collaboration", CollaborationStatus),
])
def test_enum_values_match_transition_table(entity: str, enum: type) -> None:
    """枚举值集合与迁移表键集合必须一致，避免"表外状态"被静默接受。"""
    values = {member.value for member in enum}
    keys = set(TRANSITIONS[entity])
    assert values == keys, f"{entity}: 枚举与迁移表不一致，仅枚举有 {values - keys}，仅表有 {keys - values}"


@given(entity=st.sampled_from(sorted(ENTITIES)), garbage=st.text(max_size=20))
def test_check_transition_never_raises(entity: str, garbage: str) -> None:
    """任意脏输入只能返回告警文本，绝不抛异常（R1 只告警的契约）。"""
    result = check_transition(entity, garbage, garbage)
    assert result is None or isinstance(result, str)
    assert warn_transition(entity, garbage, garbage) is None


@given(entity=st.sampled_from(sorted(ENTITIES)))
def test_terminal_states_are_final(entity: str) -> None:
    """终态集合必须为空，否则 completed/cancelled 可以被改写。"""
    table = TRANSITIONS[entity]
    for state, allowed in table.items():
        report = check_transition(entity, state, "running")
        if not allowed:
            assert report is not None, f"{entity}: 终态 {state} 竟然允许回到 running"


def test_known_illegal_transitions_are_reported() -> None:
    """真实回归锚点：完成/取消的轮次不能再跑，任务完成后不能再被暂停。"""
    assert check_transition("turn", "completed", "running") is not None
    assert check_transition("turn", "cancelled", "running") is not None
    assert check_transition("task", "completed", "paused") is not None
    assert check_transition("delivery", "completed", "queued") is not None
    assert check_transition("collaboration", "ended", "running") is not None
    assert check_transition("turn", "running", "completed") is None
    assert check_transition("task", "paused", "running") is None


# --------------------------------------------------------------- 预算
budget_value = st.one_of(st.none(), st.integers(min_value=-100, max_value=1_000_000),
                         st.floats(min_value=-10, max_value=1e6, allow_nan=False, allow_infinity=False))


@given(limits=st.dictionaries(st.sampled_from(BUDGET_KEYS), budget_value, max_size=4),
       usage=st.dictionaries(st.sampled_from(["total_tokens", "model_calls", "tool_calls"]),
                             st.integers(min_value=0, max_value=2_000_000), max_size=3))
def test_budget_blocking_is_exactly_inclusive_cap(limits, usage) -> None:
    """blocked 当且仅当某个已设置（非负）上限被 >= 命中；非法上限被忽略。"""
    class _Task:
        id = "task_x"
        budget = limits
        started_at = None
        finished_at = None
        progress = {}

    report = TaskBudgetService.__new__(TaskBudgetService)  # 只测纯计算，不碰库
    from agent_workbench.runtime.budget import BudgetReport, _as_non_negative, _wall_seconds  # noqa: F401

    expected = []
    mapping = {"max_tokens": "total_tokens", "max_model_calls": "model_calls",
               "max_tool_calls": "tool_calls", "max_wall_seconds": "wall_seconds"}
    effective = {k: _as_non_negative(v) for k, v in limits.items()}
    for key, usage_key in mapping.items():
        if effective.get(key) is not None and usage.get(usage_key, 0) >= effective[key]:
            expected.append(key)
    assert (_as_non_negative(0) == 0)  # 0 是合法硬上限
    assert _as_non_negative(-1) is None and _as_non_negative(None) is None
    assert _as_non_negative(True) is None
    # 直接验证真实实现的计算（构造最小依赖）
    from agent_workbench.domain.entities import Task
    task = Task(id="t", title="t", goal="", status="running", budget=limits,
                created_at="2026-01-01T00:00:00+00:00", updated_at="2026-01-01T00:00:00+00:00")

    class _Tasks:
        def get(self, task_id):
            return task

        def usage(self, task_id):
            return {"total_tokens": usage.get("total_tokens", 0),
                    "model_calls": usage.get("model_calls", 0),
                    "tool_calls": usage.get("tool_calls", 0)}

    class _Repo:
        tasks = _Tasks()

    service = TaskBudgetService(_Repo())
    report = service.evaluate("t")
    assert report is not None
    assert sorted(item.kind for item in report.exceeded) == sorted(expected), (
        f"limits={limits} usage={usage} exceeded={[i.kind for i in report.exceeded]} expected={expected}")


@given(limits=st.dictionaries(st.sampled_from(BUDGET_KEYS), st.integers(min_value=0, max_value=1000), max_size=4),
       percent=st.integers(min_value=-50, max_value=500))
def test_raise_limits_strictly_increases_and_keeps_user_intent(limits, percent) -> None:
    class _Task:
        budget = dict(limits)

    from agent_workbench.runtime.budget import BudgetExceeded, BudgetReport

    exceeded = [BudgetExceeded(kind=k, limit=v, observed=float(v), label=k) for k, v in limits.items()]
    report = BudgetReport(task_id="t", usage={}, limits={k: float(v) for k, v in limits.items()},
                          exceeded=exceeded)
    raised = raise_budget_limits(_Task(), report, percent=percent)
    for key, value in limits.items():
        assert raised[key] > value, f"{key} 未严格提高（{value} -> {raised[key]}）"
    assert set(raised) == set(limits), "提高预算不得新增无关键"


def test_clear_budget_removes_only_caps() -> None:
    class _Task:
        budget = {"max_tokens": 10, "max_model_calls": 3, "note": "keep"}

    cleared = clear_budget_limits(_Task())
    assert cleared == {"note": "keep"}


# --------------------------------------------------------------- 守卫
@given(tool=st.sampled_from(["read_file", "read_symbol", "list_files", "run_command", "write_file"]),
       repeat=st.integers(min_value=1, max_value=8),
       threshold=st.integers(min_value=1, max_value=5))
@settings(suppress_health_check=[__import__("hypothesis").HealthCheck.function_scoped_fixture])
def test_guard_only_blocks_repeated_reads_at_threshold(tmp_db, tool, repeat, threshold) -> None:
    guard = ExecutionGuard(tmp_db, config=GuardConfig(repeat_tool_threshold=threshold))
    args = {"path": "a.py"}
    decisions = [guard.before_tool(tool, args) for _ in range(repeat)]
    blocked = [d for d in decisions if not d.allowed]
    if tool in {"read_file", "read_symbol"}:
        # 没有内容证据时，只有"窗口内重复 >= 阈值且上次无进展"才拦。
        assert all(d.kind == "repeat_blocked" for d in blocked)
    else:
        assert not blocked, f"{tool} 不应被重复读取规则拦截"


def test_guard_disabled_allows_everything(tmp_db) -> None:
    guard = ExecutionGuard(tmp_db, config=GuardConfig(enabled=False))
    assert all(guard.before_tool("read_file", {"path": "a"}).allowed for _ in range(50))


def test_guard_content_evidence_resets_on_change(tmp_db) -> None:
    guard = ExecutionGuard(tmp_db, config=GuardConfig(repeat_tool_threshold=3))
    args = {"path": "a.py"}
    fingerprint = ExecutionGuard.tool_fingerprint("read_file", args)
    request_key = ExecutionGuard.read_request_key("read_file", args)
    assert guard.before_tool("read_file", args).allowed
    guard.note_tool_result(fingerprint, progressed=True, request_key=request_key,
                           content_digest="h1")
    assert guard.before_tool("read_file", args).allowed
    guard.note_tool_result(fingerprint, progressed=False, request_key=request_key,
                           content_digest="h1")
    guard.note_tool_result(fingerprint, progressed=False, request_key=request_key,
                           content_digest="h1")
    decision = guard.before_tool("read_file", args)
    assert not decision.allowed and decision.kind == "repeat_blocked"
    # 内容变了 = 获得新证据，必须重新放行
    guard.note_tool_result(fingerprint, progressed=True, request_key=request_key,
                           content_digest="h2")
    assert guard.before_tool("read_file", args).allowed


# --------------------------------------------------------------- 副作用
@given(tool=st.sampled_from(["write_file", "apply_patch", "run_command", "http_request", "read_file"]),
       args=st.dictionaries(st.text(max_size=8), st.one_of(st.text(max_size=10), st.integers()), max_size=4))
def test_policy_for_never_claims_idempotency_it_cannot_prove(tool, args) -> None:
    policy = policy_for(tool, args)
    assert policy in {LOCAL_CACHE, SERVER_IDEMPOTENT, UNCERTAIN_ONLY, READ_ONLY}
    if tool in {"write_file", "apply_patch"}:
        assert policy == LOCAL_CACHE
    if tool == "http_request" and not args.get("idempotency_key"):
        assert policy == UNCERTAIN_ONLY


def test_run_command_policy_splits_readonly_from_uncertain() -> None:
    assert policy_for("run_command", {"command": "git status"}) == READ_ONLY
    assert policy_for("run_command", {"command": "pytest -q"}) == UNCERTAIN_ONLY
    assert is_read_only_command("git status") is True
    assert is_read_only_command("git status > out.txt") is False
    assert is_read_only_command("ls | Out-File x") is False


@given(args=st.dictionaries(st.text(min_size=1, max_size=8),
                            st.one_of(st.text(max_size=10), st.integers(), st.booleans()), max_size=5))
def test_key_is_stable_under_dict_ordering(args) -> None:
    reordered = dict(reversed(list(args.items())))
    assert make_key("s", "write_file", args) == make_key("s", "write_file", reordered)


def test_canonical_args_drops_adapter_only_hint() -> None:
    assert canonical_args("run_command", {"command": "ls", "retry_safe": True}) == {"command": "ls"}
    assert canonical_args("write_file", {"path": "a", "retry_safe": True})["retry_safe"] is True


def test_scope_prefers_delivery_identity() -> None:
    assert scope_for("write_file", LOCAL_CACHE, delivery_id="d1", turn_id="t1", task_id=None,
                     session_id="s1") == "delivery:d1"
    assert scope_for("write_file", LOCAL_CACHE, delivery_id=None, turn_id="t1", task_id=None,
                     session_id="s1") == "turn:t1"
