"""Request bodies for the REST surface.

Kept intentionally close to ``AppService`` signatures: the transport layer must
not invent business rules. Validation here is shape-only; semantic checks stay
in the service so both Qt UI and REST clients get identical errors.
"""

from __future__ import annotations

from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ModelPayload(BaseModel):
    id: str | None = None
    display_name: str = ""
    provider: str = "openai-compatible"
    base_url: str = ""
    model_id: str = ""
    context_limit: int = Field(default=128_000, ge=1_000, le=10_000_000)
    max_output: int = Field(default=8_192, ge=1, le=1_000_000)
    timeout_s: float = Field(default=180.0, gt=0, le=3_600)
    # PUT /models/{id}: None/omitted preserves the existing JSON object;
    # an explicit {} clears it. POST creates use None as an empty object.
    params: dict[str, Any] | None = Field(default=None, description="模型参数；更新时 None 保留原值，{} 显式清空")
    capabilities: dict[str, Any] | None = Field(default=None, description="模型能力标记；更新时 None 保留原值，{} 显式清空")
    enabled: bool = True
    api_key: str | None = None


class ProbePayload(BaseModel):
    model: ModelPayload
    api_key: str | None = None


class AgentPayload(BaseModel):
    name: str
    model_config_id: str = ""
    role: str = "worker"
    description: str = ""
    system_prompt: str = ""
    tool_policy: dict[str, Any] | None = None
    permissions: dict[str, bool] | None = None
    default_workspace: str | None = None
    adapter_type: str = "pydantic_ai"
    memory_scope: str = "session"
    execution_mode: str = "agent"
    reviewer_slot: str = ""


class AgentPatch(BaseModel):
    name: str | None = None
    model_config_id: str | None = None
    role: str | None = None
    description: str | None = None
    system_prompt: str | None = None
    tool_policy: dict[str, Any] | None = None
    permissions: dict[str, bool] | None = None
    default_workspace: str | None = None
    adapter_type: str | None = None
    memory_scope: str | None = None
    execution_mode: str | None = None
    reviewer_slot: str | None = None
    enabled: bool | None = None


class SessionPayload(BaseModel):
    name: str = ""
    model_config_id: str | None = None
    workspace_path: str | None = None
    system_prompt: str = ""
    permissions: dict[str, bool] | None = None
    memory_enabled: bool = False
    adapter_type: str | None = None
    web_account_id: str | None = None
    agent_id: str | None = None
    session_overrides: dict[str, Any] | None = None
    tool_policy: dict[str, Any] | None = None
    memory_scope: str | None = None
    allow_permission_elevation: bool = False
    context_kind: str = "task"  # task | direct | group_member（V3 G06）
    parent_group_session_id: str | None = None


class SessionPatch(BaseModel):
    name: str | None = None
    model_config_id: str | None = None
    workspace_path: str | None = None
    system_prompt: str | None = None
    permissions: dict[str, bool] | None = None
    memory_enabled: bool | None = None
    adapter_type: str | None = None
    agent_id: str | None = None
    session_overrides: dict[str, Any] | None = None
    tool_policy: dict[str, Any] | None = None
    memory_scope: str | None = None


class MessagePayload(BaseModel):
    text: str
    # 画布节点引用（规格 §12）：服务端核验 owner/workspace/revision/generation 后
    # 持久化为消息 metadata，再在 context assembly 注入受限数据区。
    canvas_refs: list[dict] | None = None


class WorkspacePayload(BaseModel):
    workspace_path: str | None = None
    reason: str | None = None


class PermissionPayload(BaseModel):
    permission: str


class PermissionRequestPayload(BaseModel):
    """REST counterpart of request_permission; Phase 1b enforces scope after approval in the tool layer."""

    model_config = ConfigDict(extra="forbid")

    requester_session_id: str
    permission: str
    reason: str
    scope: Any | None = None
    evidence: dict[str, Any] | None = None


class PermissionDecisionPayload(BaseModel):
    """Strict approve/deny body: cannot change permission or scope (approval != expansion)."""

    model_config = ConfigDict(extra="forbid")

    reason: str = ""


class PermissionEscalatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1)


class PermissionRevokePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = ""


class SubscriptionPayload(BaseModel):
    collaboration_id: str
    source_session_ids: list[str] | None = None
    event_kinds: list[str] | None = None
    filters: dict[str, Any] | None = None
    trigger_mode: str = "observe"
    wake_authorized: bool = False
    batch_window_ms: int = 1000
    max_events_per_wake: int = 20
    max_wakes_per_minute: int = 6
    cooldown_s: int = 10
    max_chain_depth: int = 8
    max_inbox_pending: int = 500
    priority: int = 0
    expires_at: str | None = None


class SubscriptionPatch(BaseModel):
    enabled: bool


class CollaborationPayload(BaseModel):
    member_session_ids: list[str]
    mode: str = "relay"
    direction: str = "one_way"
    edges: list[dict[str, Any]] | None = None
    initiator_session_id: str | None = None
    partner_session_id: str | None = None
    task_id: str | None = None
    objective: str = ""
    max_deliveries: int = 20
    stop_condition: str | None = None
    budget: dict[str, Any] | None = None


class GroupCreatePayload(BaseModel):
    name: str
    objective: str = ""
    member_session_ids: list[str] | None = None  # legacy：成员=任务会话
    member_agent_ids: list[str] | None = None  # V3：成员=员工（主路径）
    roles: dict[str, str] = Field(default_factory=dict)
    workspace_path: str | None = None
    max_rounds: int = 0
    retry_limit: int = Field(default=5, ge=0, le=100)
    # 普通群组默认是持续对话；工程任务/末位验收必须由用户显式选择 task。
    handoff: str = "message"  # task（消息当任务轮）| message（会话式收消息自然回复）
    budget: dict[str, Any] | None = None


class GroupMemberPolicyPayload(BaseModel):
    """群组范围内人工定义的成员工具执行能力（26）。

    permissions 可放大会话权限（临时、仅群组内生效，不写回会话表）；
    allow/deny 复用 tool_policy 白名单语义；expires_at 到期后自动失效。
    """
    permissions: dict[str, bool] = Field(default_factory=dict)
    allow: list[str] = Field(default_factory=list)
    deny: list[str] = Field(default_factory=list)
    stage_roles: dict[str, Any] = Field(default_factory=dict)
    expires_at: str | None = None


class StructuredMemberIntent(BaseModel):
    """结构化成员意图（Structured Intent，Migration 28 语义层）。

    对象形态收紧：``goal`` 与 ``done_criteria`` 必填（去空白后非空），
    否则建组/更新成员意图 422；legacy 纯字符串仍兼容（审计只告警不阻断）。
    """
    role: str = Field(default="", max_length=2000)
    goal: str = Field(..., max_length=2000)
    scope: str = Field(default="", max_length=2000)
    done_criteria: str = Field(..., max_length=2000)
    handoff_rule: str = Field(default="", max_length=2000)
    text: str = Field(default="", max_length=4000)
    # 群组成员级深度思考：二态显式覆盖（off=关闭，high=开启）。
    # 不在群组内继承 model_configs.params["thinking"]；该默认只用于非群组会话。
    thinking: Literal["off", "high"] = "off"

    @model_validator(mode="after")
    def _require_goal_and_done_criteria(self):
        if not self.goal.strip():
            raise ValueError("结构化意图对象必须填写 goal（成员目标）")
        if not self.done_criteria.strip():
            raise ValueError("结构化意图对象必须填写 done_criteria（完成判据）")
        return self


class GroupMemberIntentsPayload(BaseModel):
    """群组人工定义的成员分工（session_id -> 职责/交付物）。

    值兼容 legacy 纯字符串与结构化对象（role / goal / scope / done_criteria /
    handoff_rule）；纯字符串原样保存，结构化对象归一化后保存。
    """
    intents: dict[str, str | StructuredMemberIntent] = Field(default_factory=dict)


class GroupRoutePayload(BaseModel):
    source_session_id: str
    target_session_id: str
    direction: str = "one_way"
    header_text: str = Field(default="", max_length=2000)
    footer_text: str = Field(default="", max_length=2000)


class GroupUpdatePayload(BaseModel):
    name: str | None = None
    objective: str | None = None
    speak_policy: str | None = None
    max_rounds: int | None = None
    retry_limit: int | None = Field(default=None, ge=0, le=100)
    auto_relay: bool | None = None
    routes: list[GroupRoutePayload] | None = None


class GroupMemberPayload(BaseModel):
    session_id: str
    agent_id: str | None = None
    role: str = "speaker"
    # 群组内人工身份位：worker / reviewer_a / reviewer_b。后端只在成员档案
    # 已手动配置为 chat_reviewer + 对应槽位时接受审核者绑定；运行时不做推断。
    group_role: str = "speaker"


class GroupReorderPayload(BaseModel):
    ordered_session_ids: list[str]


class GroupWorkspacePayload(BaseModel):
    workspace_path: str | None = None
    repo_root: str | None = None
    repo_required: bool | None = None


class GroupMessagePayload(BaseModel):
    sender_session_id: str
    text: str
    mention_session_ids: list[str] = Field(default_factory=list)
    client_message_id: str | None = None
    # G3：safe = 当前轮次结束后优先处理（默认）；interrupt = 立即打断当前轮次。
    mode: str = "safe"


class TaskPayload(BaseModel):
    title: str
    goal: str = ""
    owner_session_id: str | None = None
    session_ids: list[str] | None = None
    constraints: dict[str, Any] | None = None
    budget: dict[str, Any] | None = None
    acceptance: dict[str, Any] | None = None
    status: str = "draft"


class TaskResumePayload(BaseModel):
    budget_action: str | None = None
    budget_percent: int = 50


class ResolveDeliveryPayload(BaseModel):
    action: str
    note: str | None = None
    force: bool = False


class ResolveVerificationPayload(BaseModel):
    status: str
    note: str | None = None


class SupervisorPayload(BaseModel):
    model: dict[str, Any] | None = None
    values: dict[str, Any] = Field(default_factory=dict)


class SupervisorQuestionPayload(BaseModel):
    question: str
    target_session_id: str | None = None


class MemorySpacePayload(BaseModel):
    kind: str
    owner_id: str | None = None
    name: str | None = None
    workgroup_id: str | None = None


class MemoryEntryPayload(BaseModel):
    space_id: str
    title: str = ""
    content: str
    kind: str = "note"
    source: str = "auto"
    contributed_session_id: str | None = None
    entry_id: str | None = None
    actor_session_id: str | None = None


class MemoryGrantPayload(BaseModel):
    session_id: str
    space_id: str
    permission: str
    mode: str
    ttl_seconds: int | None = None
    reason: str | None = None


class MemoryInheritPayload(BaseModel):
    from_space: str
    to_space: str
    entry_ids: list[str] | None = None
    mode: str = "inherit"


class MemoryMemberPayload(BaseModel):
    session_id: str
    role: str = "member"


class MemoryFilePayload(BaseModel):
    content: str
    name: str = "MEMORY.md"


class SettingPayload(BaseModel):
    value: str


class WebAccountPayload(BaseModel):
    label: str
    url: str
    platform: str = "open-webui"
    user_data_dir: str | None = None

    @model_validator(mode="after")
    def _check_url_scheme(self) -> "WebAccountPayload":
        parsed = urlsplit(self.url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("url 必须是合法的 http/https 地址")
        return self


class HarnessSettingPayload(BaseModel):
    key: str
    value: Any


class ConnectPayload(BaseModel):
    url: str
    token: str | None = None


class ConversationMessagePayload(BaseModel):
    """统一消息发送载荷（R3-MSG，契约见 docs/messaging/API-CONTRACT.md）。"""

    content: str
    sender_session_id: str | None = None
    client_message_id: str | None = None
    mentions: list[str] = Field(default_factory=list)
    target_session_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
