from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any


AGENT_MODE_AGENT = "agent"
AGENT_MODE_CHAT_REVIEWER = "chat_reviewer"
AGENT_EXECUTION_MODES = (AGENT_MODE_AGENT, AGENT_MODE_CHAT_REVIEWER)

REVIEWER_SLOT_NONE = ""
REVIEWER_SLOT_A = "reviewer_a"
REVIEWER_SLOT_B = "reviewer_b"
REVIEWER_SLOTS = (REVIEWER_SLOT_NONE, REVIEWER_SLOT_A, REVIEWER_SLOT_B)

CHAT_REVIEWER_PERMISSIONS: dict[str, bool] = {
    "read": True,
    "write": False,
    "terminal": False,
    "dangerous": False,
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass(slots=True)
class ModelConfig:
    id: str
    display_name: str
    provider: str
    base_url: str
    model_id: str
    credential_ref: str | None = None
    context_limit: int = 128_000
    max_output: int = 8_192
    timeout_s: float = 180.0
    params: dict[str, Any] = field(default_factory=dict)
    capabilities: dict[str, Any] = field(default_factory=dict)
    enabled: bool = True
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)

    def snapshot(self) -> dict[str, Any]:
        return {
            "model_config_id": self.id,
            "display_name": self.display_name,
            "provider": self.provider,
            "base_url": self.base_url,
            "model_id": self.model_id,
            "context_limit": self.context_limit,
            "max_output": self.max_output,
            "timeout_s": self.timeout_s,
            "params": dict(self.params),
            "capabilities": dict(self.capabilities),
        }


@dataclass(slots=True)
class AgentProfile:
    """Reusable configuration. It never runs and never owns a turn."""

    id: str
    name: str
    role: str = "worker"
    description: str = ""
    avatar: str = ""
    skill_ids: list[str] = field(default_factory=list)
    default_budget_policy: dict[str, Any] = field(default_factory=dict)
    model_config_id: str = ""
    adapter_type: str = "pydantic_ai"
    system_prompt: str = ""
    tool_policy: dict[str, Any] = field(default_factory=dict)
    permissions: dict[str, bool] = field(
        default_factory=lambda: {"read": True, "write": False, "terminal": False, "dangerous": False}
    )
    default_workspace: str | None = None
    memory_scope: str = "session"
    execution_mode: str = "agent"
    reviewer_slot: str = ""
    enabled: bool = True
    archived: bool = False
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)

    def snapshot(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "role": self.role,
            "description": self.description,
            "model_config_id": self.model_config_id,
            "adapter_type": self.adapter_type,
            "system_prompt": self.system_prompt,
            "tool_policy": dict(self.tool_policy),
            "permissions": dict(self.permissions),
            "default_workspace": self.default_workspace,
            "memory_scope": self.memory_scope,
            "execution_mode": self.execution_mode,
            "reviewer_slot": self.reviewer_slot,
        }

    @classmethod
    def from_snapshot(cls, value: dict[str, Any]) -> "AgentProfile":
        data = dict(value or {})
        return cls(
            id=str(data.get("id") or ""),
            name=str(data.get("name") or "Agent"),
            role=str(data.get("role") or "worker"),
            description=str(data.get("description") or ""),
            model_config_id=str(data.get("model_config_id") or ""),
            adapter_type=str(data.get("adapter_type") or "pydantic_ai"),
            system_prompt=str(data.get("system_prompt") or ""),
            tool_policy=dict(data.get("tool_policy") or {}),
            permissions=dict(data.get("permissions") or {}),
            default_workspace=data.get("default_workspace"),
            memory_scope=str(data.get("memory_scope") or "session"),
            execution_mode=str(data.get("execution_mode") or "agent"),
            reviewer_slot=str(data.get("reviewer_slot") or ""),
        )


@dataclass(slots=True)
class Session:
    id: str
    name: str
    model_config_id: str
    model_snapshot: dict[str, Any]
    workspace_path: str | None = None
    context_kind: str = "task"  # task | direct | group_member（V3 G06）
    parent_group_session_id: str | None = None  # group_member 所属群组会话
    agent_id: str | None = None
    system_prompt: str = ""
    permissions: dict[str, bool] = field(
        default_factory=lambda: {"read": True, "write": False, "terminal": False, "dangerous": False}
    )
    memory_enabled: bool = False
    status: str = "idle"
    connection_state: str = "unknown"
    connection_detail: str | None = None
    last_connected_at: str | None = None
    archived: bool = False
    adapter_type: str = "pydantic_ai"
    agent_snapshot: dict[str, Any] = field(default_factory=dict)
    session_overrides: dict[str, Any] = field(default_factory=dict)
    tool_policy: dict[str, Any] = field(default_factory=dict)
    memory_scope: str = "session"
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)

    @property
    def model_id(self) -> str:
        return str(self.model_snapshot.get("model_id", ""))

    @property
    def model_display_name(self) -> str:
        return str(self.model_snapshot.get("display_name", self.model_id))


@dataclass(slots=True)
class SessionEvent:
    seq: int
    event_id: str
    kind: str
    session_id: str | None = None
    source_session_id: str | None = None
    collaboration_id: str | None = None
    turn_id: str | None = None
    task_id: str | None = None
    status: str | None = None
    trace_id: str | None = None
    correlation_id: str | None = None
    causation_id: str | None = None
    root_turn_id: str | None = None
    chain_depth: int = 0
    payload: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=utc_now)


@dataclass(slots=True)
class SessionSubscription:
    id: str
    subscriber_session_id: str
    collaboration_id: str | None = None
    source_session_ids: list[str] = field(default_factory=list)
    event_kinds: list[str] = field(default_factory=list)
    filter: dict[str, Any] = field(default_factory=dict)
    trigger_mode: str = "observe"
    enabled: bool = True
    status: str = "watching"
    status_reason: str | None = None
    backfill_mode: str = "now"
    backfill_from_seq: int | None = None
    backfill_from_time: str | None = None
    backfill_limit: int = 200
    cursor_seq: int = 0
    batch_window_ms: int = 1000
    max_events_per_wake: int = 20
    max_wakes_per_minute: int = 6
    cooldown_s: int = 10
    max_chain_depth: int = 8
    max_inbox_pending: int = 500
    priority: int = 0
    expires_at: str | None = None
    last_wake_at: str | None = None
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)


@dataclass(slots=True)
class SessionInboxItem:
    id: str
    subscription_id: str
    session_id: str
    event_seq: int
    event_id: str
    kind: str
    payload: dict[str, Any] = field(default_factory=dict)
    status: str = "queued"
    attempt_count: int = 0
    created_at: str = field(default_factory=utc_now)
    claimed_at: str | None = None
    consumed_at: str | None = None
    error: str | None = None


@dataclass(slots=True)
class Turn:
    id: str
    session_id: str
    seq: int
    trigger: str
    status: str = "queued"
    collaboration_id: str | None = None
    source_delivery_id: str | None = None
    task_id: str | None = None
    subscription_id: str | None = None
    inbox_event_id: str | None = None
    chain_depth: int = 0
    trace_id: str | None = None
    correlation_id: str | None = None
    causation_id: str | None = None
    root_turn_id: str | None = None
    error: str | None = None
    usage: dict[str, Any] | None = None
    execution_context: dict[str, Any] | None = None
    started_at: str | None = None
    finished_at: str | None = None
    created_at: str = field(default_factory=utc_now)


@dataclass(slots=True)
class Message:
    id: str
    session_id: str
    turn_id: str | None
    seq: int
    role: str
    kind: str
    content: str
    metadata: dict[str, Any] | None = None
    created_at: str = field(default_factory=utc_now)


@dataclass(slots=True)
class ToolCall:
    id: str
    session_id: str
    turn_id: str | None
    call_id: str
    tool_name: str
    args: dict[str, Any] | None
    status: str
    task_id: str | None = None
    stdout: str | None = None
    stderr: str | None = None
    exit_code: int | None = None
    result_text: str | None = None
    error: str | None = None
    duration_ms: int | None = None
    attachment_path: str | None = None
    # Phase 1b：覆盖本次调用的授权 ID；grant_revoked_mid_turn 记录回合中途撤销。
    grant_id: str | None = None
    grant_revoked_mid_turn: bool = False
    created_at: str = field(default_factory=utc_now)
    finished_at: str | None = None


@dataclass(slots=True)
class Collaboration:
    id: str
    mode: str
    initiator_session_id: str
    partner_session_id: str
    direction: str
    status: str
    max_deliveries: int = 20
    delivery_count: int = 0
    initial_task: str | None = None
    stop_condition: str | None = None
    ended_reason: str | None = None
    task_id: str | None = None
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)


@dataclass(slots=True)
class Delivery:
    id: str
    collaboration_id: str
    sender_session_id: str
    recipient_session_id: str
    source_turn_id: str | None
    causation_id: str | None
    body: str
    status: str = "queued"
    attempt_count: int = 0
    task_id: str | None = None
    chain_depth: int = 0
    trace_id: str | None = None
    correlation_id: str | None = None
    created_at: str = field(default_factory=utc_now)
    claimed_at: str | None = None
    completed_at: str | None = None
    error: str | None = None
    message_id: str | None = None


@dataclass(slots=True)
class Task:
    id: str
    title: str
    goal: str = ""
    status: str = "draft"
    owner_session_id: str | None = None
    constraints: dict[str, Any] = field(default_factory=dict)
    budget: dict[str, Any] = field(default_factory=dict)
    progress: dict[str, Any] = field(default_factory=dict)
    acceptance: dict[str, Any] = field(default_factory=dict)
    repo_root: str | None = None
    repo_required: bool = False
    push_remote: str = "origin"
    push_branch: str | None = None
    auto_push_on_pass: bool = False
    auto_approve_agent_plan: bool = False
    approval_policy: str = "human_only"  # human_only | agent_reviewer | auto
    approver_session_id: str = ""
    requires_human_approval: list[str] = field(default_factory=list)
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)
    started_at: str | None = None
    finished_at: str | None = None


@dataclass(slots=True)
class RecoveryAction:
    id: str
    delivery_id: str
    action: str
    actor: str = "user"
    note: str | None = None
    before_status: str = "uncertain"
    after_status: str = "uncertain"
    created_at: str = field(default_factory=utc_now)


@dataclass(slots=True)
class ExternalEffect:
    id: str
    idempotency_key: str
    session_id: str
    tool_name: str
    status: str = "started"
    delivery_id: str | None = None
    turn_id: str | None = None
    task_id: str | None = None
    tool_call_id: str | None = None
    args_hash: str | None = None
    result_json: str | None = None
    error: str | None = None
    policy: str = "unknown"
    idempotency_scope: str | None = None
    attempt_count: int = 1
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)


@dataclass(slots=True)
class BudgetEvent:
    id: str
    task_id: str
    kind: str
    limit_value: str | None = None
    observed_value: str | None = None
    action: str = "paused"
    note: str | None = None
    created_at: str = field(default_factory=utc_now)


@dataclass(slots=True)
class CollaborationEdge:
    id: str
    collaboration_id: str
    source_session_id: str
    target_session_id: str
    forward_mode: str = "full"
    created_at: str = field(default_factory=utc_now)



@dataclass(slots=True)
class AgentGroup:
    """多 Agent 群组：协作之上的薄控制器（成员各持独立 Session）。"""

    id: str
    name: str
    objective: str = ""
    status: str = "active"  # active | paused | stopped | ended | archived（运行态四态 + 归档标记）
    workspace_path: str | None = None
    repo_root: str | None = None
    repo_required: bool = False
    speak_policy: str = "round_robin"
    handoff: str = "task"  # task（消息当任务轮跑工具）| message（会话式收消息自然回复）
    max_rounds: int = 0  # 0 = 不限
    auto_relay: bool = True
    collaboration_id: str | None = None
    task_id: str | None = None
    ended_reason: str | None = None
    # G1/G2：轮次与验收。round_no 从 0 开始，第一次从末位回到首位时变成 1。
    round_no: int = 0
    verdict: str | None = None  # None=未验收 | accepted | rejected
    verdict_reason: str | None = None
    retry_limit: int = 5
    retry_count: int = 0
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)

    def snapshot(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "objective": self.objective,
            "status": self.status,
            "workspace_path": self.workspace_path,
            "repo_root": self.repo_root,
            "repo_required": bool(self.repo_required),
            "speak_policy": self.speak_policy,
            "max_rounds": self.max_rounds,
            "auto_relay": bool(self.auto_relay),
            "collaboration_id": self.collaboration_id,
            "task_id": self.task_id,
            "ended_reason": self.ended_reason,
            "round_no": self.round_no,
            "verdict": self.verdict,
            "verdict_reason": self.verdict_reason,
            "retry_limit": self.retry_limit,
            "retry_count": self.retry_count,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(slots=True)
class GroupInterjection:
    """人工插话：不打断当前轮次，在下一个安全边界处理。"""

    id: str
    group_id: str
    sender_id: str
    content: str
    message_id: str | None = None
    mention_session_ids: tuple[str, ...] = ()
    mode: str = "safe"  # safe | interrupt
    status: str = "pending"  # pending | handled
    created_at: str = field(default_factory=utc_now)
    handled_at: str | None = None


@dataclass(slots=True)
class GroupMember:
    group_id: str
    agent_id: str | None = None  # V3：群组成员锚定员工身份（旧行可为空=legacy）
    session_id: str | None = None  # 执行载体（群组成员上下文会话），V3 后由服务生成
    role: str = "member"  # user | speaker | reviewer | ...
    speak_order: int = 0
    joined_at: str = field(default_factory=utc_now)


@dataclass(slots=True)
class GroupSession:
    """群组会话：一次具体协作（群组本身长期存在）。"""

    id: str
    group_id: str
    title: str = ""
    objective: str = ""
    workspace_path: str | None = None
    status: str = "active"  # active | paused | ended
    round_no: int = 0
    max_rounds: int = 0
    budget_policy_id: str | None = None
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)


@dataclass(slots=True)
class ExecutionEvent:
    id: str
    session_id: str | None
    turn_id: str | None
    task_id: str | None
    collaboration_id: str | None
    kind: str
    tool_name: str | None
    status: str | None
    payload: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=utc_now)


@dataclass(slots=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    requests: int = 0
    tool_calls: int = 0
    cost: Decimal | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "requests": self.requests,
            "tool_calls": self.tool_calls,
            "cost": str(self.cost) if self.cost is not None else None,
            "raw": self.raw,
        }
