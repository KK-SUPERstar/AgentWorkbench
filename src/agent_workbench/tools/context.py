from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable


@dataclass
class ActiveCollaboration:
    collaboration_id: str
    mode: str
    self_session_id: str
    peer_session_id: str
    peer_name: str
    allowed_targets: dict[str, str] = field(default_factory=dict)
    send: Callable[[str, str], Awaitable[dict]] | None = None
    finish: Callable[[str], Awaitable[dict]] | None = None


@dataclass
class SessionDeps:
    session_id: str
    session_name: str
    workspace_root: Path | None
    permissions: dict[str, bool]
    attachments_dir: Path
    # Hash of the final per-turn permission/deny/gate snapshot for audit.
    policy_hash: str = ""
    # Runtime-owned agent/turn/assignment/revision identity. Tools must not
    # accept model-provided values as a replacement for this object.
    execution_identity: Any | None = None
    max_output_chars: int = 20_000
    default_command_timeout: float = 120.0
    collaboration: ActiveCollaboration | None = None
    peer_signals: Callable[[str | None], list[dict[str, Any]]] | None = None
    memory_context: str = ""
    memory_authorized: bool = False
    side_effects: Any | None = None
    turn_id: str | None = None
    agent_id: str | None = None
    read_advice: Callable[[dict[str, Any]], None] | None = None
    # 群组模式：message 只带 handoff；task 才额外注入验收回调与工具。
    group_id: str | None = None
    group_handoff: str | None = None
    group_verdict: Callable[[bool, str], Awaitable[dict[str, Any]]] | None = None
    group_is_last_speaker: bool = False
    # D-1：成员自报完成判据与证据；D-3：共享工作区写入声明（返回冲突信息）。
    done_criteria_report: Callable[[bool, str], Awaitable[dict[str, Any]]] | None = None
    group_file_write: Callable[[str, str], dict[str, Any]] | None = None
    # P1 元工具：human-in-the-loop 提问回调与任务预算只读快照回调。
    user_question: Callable[[str, str], Awaitable[dict[str, Any]]] | None = None
    budget_snapshot: Callable[[], Awaitable[dict[str, Any]]] | None = None
    # 人工定义的成员分工（26）：本成员在群组内的职责/交付物，非空时注入系统提示。
    # 结构化意图（Migration 28）：可带 role/goal/scope/done_criteria/handoff_rule。
    member_intent: str = ""
    # 结构化意图：群组总目标（Task.goal / group.objective），注入在成员意图之前。
    group_objective: str = ""
    # 群组成员级深度思考（二态显式覆盖）：off / high；非群组会话为 None。
    member_thinking: str | None = None
    # 结构化意图：成员显式上报意图状态 blocked / need_info / handoff 的回调。
    # 群组 relay（handoff != message）与独立 relay 协作都会注入该回调。
    group_intent_signal: Callable[[str, str, Any], Awaitable[dict[str, Any]]] | None = None
    # 独立 relay 协作（非群组载体）的协作 id；用于注入 <collaboration-intent> 并开放 report_intent。
    relay_collaboration_id: str | None = None
    # 群组范围内人工定义的工具执行能力（26）：可放大会话权限（临时、仅群组内），
    # allow/deny 复用 tool_policy 白名单语义。
    group_tool_policy: dict[str, Any] | None = None
    # 画布服务（G4：AI 工具与 HTTP 共用同一 CanvasService 状态机）。
    canvas_service: Any | None = None
    # ContextManager：Runtime 管理的上下文服务（pin 注入 + 压缩执行器）。
    context_manager: Any | None = None
    pinned_facts: str = ""
    active_user_message: str = ""
    # 任务规划/事件级同步：共享 TaskPlanningService 与当前任务/阶段快照文本。
    planning: Any | None = None
    planning_task_id: str | None = None
    stage_context: str = ""
    # Verifier 角色（legacy：reviewer 兼任 verifier）：只读工具集 + 白名单验证 + 结构化报告。
    verifier_mode: bool = False
    # 三角色两道关口：Reviewer A（跑测试审结论）与 Verifier B（只读审完成度，不跑测试）。
    reviewer_gate_mode: bool = False
    completion_verifier_mode: bool = False
    stage_gate_role: str | None = None
    verifier_stage_id: str | None = None
    verifier_revision: int | None = None
    verifier_checks: list[dict[str, Any]] = field(default_factory=list)
    verifier_baseline_commit: str | None = None
    verifier_commit_sha: str | None = None
    # Phase 1a：结构化权限申请服务（PermissionService）；无则 request_permission 不可用。
    permission_service: Any | None = None
    # Phase 1b：实时授权查询（每次工具调用按 DB 当前 grant/scope/expiry 判定）。
    permission_repo: Any | None = None
    session_repo: Any | None = None
    tool_grant_audit: Callable[[str, dict[str, Any]], None] | None = None
    causal_slice: dict[str, Any] | None = None
    causal_context: str = ""
    # 审计/评审角色（非 bound verifier 流程）同样强制只读：无 write/terminal/git push。
    audit_readonly: bool = False
    # 指定的只读基线审批 agent：只读隔离 + 只能调用 decide_task_baseline。
    plan_approver_mode: bool = False
