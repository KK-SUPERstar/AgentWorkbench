"""事件目录（Event Type Catalog）。

R1 目标：把散落在 131+ 个 ``emit`` 调用点的事件种类收成**唯一登记处**，并显式区分
「必须持久化后才允许分发」的控制类事件与「可丢」的观测类事件。

三条语义约定（R1 只登记，不改变现有分发路径）：

1. **critical = True**：该事件属于控制面，``EventBus.emit`` 必须先由 journal 同步落库
   （``accepts()`` 为真且 ``append()`` 返回 seq），落库失败则**丢弃分发**并在 stderr 留痕。
   这正是 H1 已实现的「EventBus 已派发但 SQLite 未写」崩溃窗口的封堵方式。
2. **critical = False**：观测类事件（流式增量、UI 计数、harness 进度）允许丢失；丢失只影响
   实时观感，不影响状态机与恢复。
3. **崩溃恢复**：critical 事件在 journal 里有 ``seq``，重启后由订阅方按 ``backfill_from_seq``
   回放；对外副作用（工具/投递）恢复时按 ``recovery`` 字段的语义降级为 ``uncertain`` 或重投，
   **不得**把已执行的外部调用当作未执行重放。

改动本文件必须同步 ``tests/test_event_catalog.py``：它用 AST 扫描全部 ``emit`` 调用点，
未登记即失败。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class EventSpec:
    """单个事件种类的登记信息（纯元数据，不参与运行时判断）。"""

    kind: str
    category: str
    critical: bool
    owner: str
    recovery: str = "none"
    summary: str = ""


def _spec(
    kind: str,
    category: str,
    *,
    critical: bool = False,
    owner: str,
    recovery: str = "none",
    summary: str = "",
) -> EventSpec:
    return EventSpec(
        kind=kind,
        category=category,
        critical=critical,
        owner=owner,
        recovery=recovery,
        summary=summary,
    )


_SPECS: tuple[EventSpec, ...] = (
    # ---- 会话 ----
    _spec("session_created", "session", owner="application/service", summary="会话创建"),
    _spec("session_updated", "session", owner="application/service", summary="会话字段更新"),
    _spec("session_deleted", "session", owner="application/service", summary="会话删除"),
    _spec("session_archived", "session", owner="application/service", summary="会话归档"),
    _spec(
        "session_status", "session", critical=True, owner="runtime/session_worker",
        recovery="source_of_truth", summary="会话状态迁移（idle/running/tool/paused/failed/ended）",
    ),
    _spec(
        "session_connection", "session", critical=True, owner="runtime/session_worker",
        recovery="recompute_on_start", summary="连接状态（auth_missing/auth_expired/disconnected…）",
    ),
    _spec(
        "session_workspace_changed", "session", critical=True, owner="application/service",
        recovery="source_of_truth", summary="工作区绑定变更，索引需按新工作区重建",
    ),
    _spec(
        "workspace_required", "session", critical=True, owner="runtime/session_worker",
        recovery="blocking_prompt", summary="缺少工作区，轮次被前置拦截",
    ),
    _spec(
        "session_permission_granted", "session", critical=True, owner="application/service",
        recovery="source_of_truth", summary="会话权限授予",
    ),
    _spec(
        "session_permission_revoked", "session", critical=True, owner="application/service",
        recovery="source_of_truth", summary="会话权限撤销",
    ),
    # ---- Phase 1a 权限申请/审批（结构化事件；不复用 report_intent） ----
    _spec(
        "permission.requested", "permission", critical=True, owner="application/services/permissions",
        recovery="source_of_truth", summary="结构化权限申请（permission_requests pending）",
    ),
    _spec(
        "permission.granted", "permission", critical=True, owner="application/services/permissions",
        recovery="source_of_truth", summary="权限申请批准并生成 grant（grant_id 行 ID）",
    ),
    _spec(
        "permission.denied", "permission", critical=True, owner="application/services/permissions",
        recovery="source_of_truth", summary="权限申请被人工驳回",
    ),
    _spec(
        "permission.escalated", "permission", critical=True, owner="application/services/permissions",
        recovery="source_of_truth", summary="权限申请标记升级（Phase 1a 状态占位）",
    ),
    _spec(
        "permission.expired", "permission", critical=True, owner="runtime/permission_expiry",
        recovery="source_of_truth", summary="权限申请 24h 过期（幂等）",
    ),
    _spec(
        "permission.revoked", "permission", critical=True, owner="application/services/permissions",
        recovery="source_of_truth", summary="按 grant_id 撤销授权（立即生效）",
    ),
    # ---- 轮次 ----
    _spec(
        "turn_started", "turn", critical=True, owner="runtime/session_worker",
        recovery="mark_interrupted", summary="轮次开始；崩溃后未收尾的轮次标 interrupted",
    ),
    _spec(
        "turn_finished", "turn", critical=True, owner="runtime/session_worker",
        recovery="mark_interrupted", summary="轮次终态（completed/failed/interrupted/cancelled）",
    ),
    _spec("turn_error", "turn", owner="runtime/session_worker", summary="结构化错误载荷（含 request_id）"),
    _spec(
        "turn_verification", "turn", critical=True, owner="runtime/session_worker",
        recovery="source_of_truth", summary="轮次验收结论",
    ),
    _spec("assistant_delta", "turn", owner="runtime/session_worker", summary="流式文本增量（可丢）"),
    _spec("assistant_done", "turn", owner="runtime/session_worker", summary="流式结束（可丢）"),
    _spec(
        "assistant_interrupted", "turn", owner="runtime/session_worker",
        summary="中断时已生成文本已落库的确认（可丢）",
    ),
    _spec("message_added", "turn", owner="runtime/session_worker", summary="消息落库通知（可丢）"),
    _spec("error", "turn", owner="runtime/*", summary="运行期错误日志事件（可丢）"),
    # ---- 工具 ----
    _spec(
        "tool_call", "tool", critical=True, owner="runtime/session_worker",
        recovery="mark_uncertain", summary="工具调用请求；恢复时不得盲目重放非幂等调用",
    ),
    _spec(
        "tool_result", "tool", critical=True, owner="runtime/session_worker",
        recovery="mark_uncertain", summary="工具结果；缺失即 uncertain",
    ),
    _spec("tool_effect", "tool", owner="runtime/side_effects", summary="副作用记录（可丢，DB 为准）"),
    _spec(
        "harness_file_read_advice", "tool", owner="tools/middleware",
        summary="重复/失效读取提示，仅提示不阻断（可丢）",
    ),
    # ---- 协作 / 投递 ----
    _spec("collaboration", "collaboration", critical=True, owner="runtime/manager", recovery="source_of_truth",
          summary="协作状态迁移"),
    _spec("group", "collaboration", critical=True, owner="runtime/group_ops", recovery="source_of_truth",
          summary="多 Agent 群组状态迁移（创建/接力/暂停/归档/删除）"),
    _spec("delivery", "delivery", critical=True, owner="runtime/manager", recovery="requeue_or_uncertain",
          summary="A→B 投递状态；重启按 running/claimed 判定重投或 uncertain"),
    # ---- 统一消息（R3-MSG）----
    _spec("message.created", "messaging", owner="runtime/group_ops",
          summary="统一消息落库（含 conversation_id / message_id / sequence）"),
    _spec("message.delivered", "messaging", owner="runtime/group_ops",
          summary="消息对应的投递已进入队列/目标已接收"),
    _spec("message.processing", "messaging", owner="runtime/turn_lifecycle",
          summary="消息触发的 Turn 开始执行"),
    _spec("message.completed", "messaging", owner="runtime/turn_lifecycle",
          summary="消息触发的 Turn 完成"),
    _spec("message.failed", "messaging", owner="runtime/group_ops",
          summary="消息投递或执行失败"),
    _spec("message.cancelled", "messaging", owner="runtime/group_ops",
          summary="消息投递被取消（成员移除/停止）"),
    _spec("message.retrying", "messaging", owner="api/conversations",
          summary="失败投递被人工重试"),
    # ---- 群组编排 ----（轮次完成 ≠ 任务完成，两者必须可区分）
    _spec("group.round_completed", "collaboration", owner="runtime/group_ops",
          summary="群组一轮接力跑完但未验收通过，轮次 +1 后回到首位"),
    _spec("group.round_evidence", "collaboration", owner="runtime/group_ops",
          summary="Worker 完成轮次后，程序从 durable 记录冻结双审证据"),
    _spec("group.review_decision", "collaboration", critical=True, owner="runtime/group_ops",
          recovery="source_of_truth", summary="双纯 Chat 审核者并行完成后的确定性 Gate 裁决"),
    _spec("group.task_completed", "collaboration", owner="runtime/group_ops",
          summary="群组任务终态（验收通过/停止/失败），整组不再派活"),
    # ---- 任务 / 订阅 ----
    _spec("task", "task", critical=True, owner="runtime/manager", recovery="source_of_truth",
          summary="任务状态迁移"),
    _spec("subscription", "subscription", critical=True, owner="runtime/subscriptions",
          recovery="source_of_truth", summary="订阅生命周期"),
    _spec("subscription_blocked", "subscription", critical=True, owner="runtime/subscriptions",
          recovery="source_of_truth", summary="订阅被限流/链深阻断"),
    # ---- 监督 ----
    _spec("supervisor", "supervisor", owner="runtime/supervisor", summary="监督状态（可丢）"),
    _spec("supervisor_alert", "supervisor", owner="runtime/supervisor", summary="监督告警（可丢）"),
    # ---- Agent / 账号 ----
    _spec("agent_created", "agent", owner="application/service", summary="Agent 创建"),
    _spec("agent_updated", "agent", owner="application/service", summary="Agent 更新"),
    _spec("agent_archived", "agent", owner="application/service", summary="Agent 归档"),
    _spec("agent_deleted", "agent", owner="application/service", summary="Agent 删除"),
    _spec("codex_approval", "agent", owner="adapters/codex", summary="Codex 审批请求（可丢）"),
    # ---- 适配器 / 运行时 ----
    _spec("adapter_retry", "runtime", owner="providers/retry", summary="重试尝试（可丢）"),
    _spec("runtime", "runtime", owner="runtime/*", summary="运行时通用事件（可丢）"),
    _spec("context_manager", "runtime", owner="runtime/context_manager",
          summary="上下文管理审计/预压缩快照事件（可丢，DB 审计为准）"),
    _spec("failed", "runtime", owner="runtime/*", summary="兼容用的失败事件（可丢）"),
    # ---- Execution Control Plane（H1.1）--------------------------------------
    _spec("execution.checkpoint.created", "execution", owner="runtime/control_plane",
          summary="检查点已保存（预算/步数暂停前）"),
    _spec("execution.paused_budget", "execution", owner="runtime/control_plane",
          summary="预算或步数耗尽，Task 已暂停等待审批"),
    _spec("execution.recovering", "execution", owner="runtime/control_plane",
          summary="恢复中：新 Worker 依据检查点重建"),
    _spec("execution.resumed", "execution", owner="runtime/control_plane",
          summary="Task 已恢复执行"),
    # ---- 群组编排器（V3.4）----------------------------------------------
    _spec("group.round_advanced", "collaboration", owner="runtime/group_ops",
          summary="编排器推进轮次并选定下一发言成员"),
    _spec("group.paused", "collaboration", owner="runtime/group_ops",
          summary="群组会话暂停（人工或策略）"),
    # ---- Harness ----
    _spec("harness_index_started", "harness", owner="runtime/index_builder", summary="后台索引开始"),
    _spec("harness_index_progress", "harness", owner="runtime/index_builder", summary="后台索引进度（节流 1s）"),
    _spec("harness_index_completed", "harness", owner="runtime/index_builder", summary="后台索引完成计数"),
    _spec("harness_index_failed", "harness", owner="runtime/index_builder", summary="后台索引失败；旧索引仍可用"),
    # ---- 画布 / 代码图谱（规格 §10）--------------------------------------
    _spec("codegraph.index.started", "canvas", owner="application/services/canvas",
          summary="索引作业受理（AW 落库 queued）"),
    _spec("codegraph.index.progress", "canvas", owner="application/services/canvas",
          summary="索引进度（真实进度来自 provider）"),
    _spec("codegraph.index.finished", "canvas", owner="application/services/canvas",
          summary="索引终态（ready/failed/cancelled/interrupted，不暗示成功）"),
    _spec("canvas.opened", "canvas", owner="application/services/canvas",
          summary="画布文档建立/就绪（open_intent=true 才自动打开）"),
    _spec("canvas.updated", "canvas", owner="application/services/canvas",
          summary="画布文档 revision 变更"),
    _spec("canvas.view.updated", "canvas", owner="application/services/canvas",
          summary="画布视图 CAS 更新"),
    _spec("canvas.deleted", "canvas", owner="application/services/canvas",
          summary="画布文档删除"),
    # ---- 任务规划双层模型（plan.*）---------------------------------------
    _spec("plan.created", "task_planning", owner="runtime/task_planning",
          summary="人工设置任务基线（生成新的不可变基线版本）"),
    _spec("plan.created_by_agent", "task_planning", owner="runtime/task_planning",
          summary="agent 自主创建基线 v1 提案（默认待人工审批，不直接改既有基线）"),
    _spec("plan.baseline_approved", "task_planning", owner="runtime/task_planning",
          summary="agent 基线提案获批（人工批准或 auto_approve_agent_plan 自动批准）"),
    _spec("plan.baseline_rejected", "task_planning", owner="runtime/task_planning",
          summary="agent 基线提案被驳回或被人类新基线替代"),
    _spec("plan.baseline_review_requested", "task_planning", owner="runtime/task_planning",
          summary="待审批 agent 基线已投递给指定的只读审批 agent"),
    _spec("plan.item_added", "task_planning", owner="runtime/task_planning",
          summary="agent 追加计划条目（可直接生效或待人工审批）"),
    _spec("plan.item_revised", "task_planning", owner="runtime/task_planning",
          summary="agent 修订已有计划条目（保留父版本）"),
    _spec("plan.item_dropped", "task_planning", owner="runtime/task_planning",
          summary="agent 提议软删计划条目（不物理删除）"),
    _spec("plan.proposal_decided", "task_planning", owner="runtime/task_planning",
          summary="人工通过/驳回 agent 计划提案"),
    _spec("plan.baseline_escalated", "task_planning", owner="runtime/task_planning",
          summary="审批 agent 有疑虑/分歧，将基线提案升级给人工裁决"),
    _spec("plan.stage_generated", "task_planning", owner="runtime/task_planning",
          summary="阶段由计划条目生成（plan_events ↔ stage_events 的 plan_item_id 衔接事件）"),
    _spec("plan.baseline_locked", "task_planning", owner="runtime/task_planning",
          summary="人工锁定当前基线/条目（agent 只能提议不能直接生效）"),
    _spec("plan.baseline_unlocked", "task_planning", owner="runtime/task_planning",
          summary="人工解锁当前基线/条目"),
    _spec("plan.status_changed", "task_planning", owner="runtime/task_planning",
          summary="计划条目状态投影变化（由 approval/stage 事件派生）"),
    # ---- 事件级同步（stage.* / artifact.* / review.* / task.completed）-----
    _spec("stage.planned", "task_planning", owner="runtime/task_planning",
          summary="阶段计划建立（stage_projection 的起点事件）"),
    _spec("artifact.submitted", "task_planning", owner="runtime/task_planning",
          summary="阶段产出提交（版本锁 revision 递增）"),
    _spec("review.requested", "task_planning", owner="runtime/task_planning",
          summary="对当前 revision 发起评审"),
    _spec("review.decided", "task_planning", owner="runtime/task_planning",
          summary="评审结论提交（pass / rework / reject；三角色模式下按 gate_role 区分两道关口）"),
    _spec("verification.requested", "task_planning", owner="runtime/task_planning",
          summary="Reviewer A 通过后请求 Verifier B 独立完成度验证（不跑测试）"),
    _spec("rework.requested", "task_planning", owner="runtime/task_planning",
          summary="返工事件：携带反馈历史投递给 producer"),
    _spec("stage.passed", "task_planning", owner="runtime/task_planning",
          summary="阶段通过事件（派生解锁后续/任务完成）"),
    _spec("stage.rejected", "task_planning", owner="runtime/task_planning",
          summary="阶段驳回事件（必须带 rollback_to 或 replan）"),
    _spec("stage.rolled_back", "task_planning", owner="runtime/task_planning",
          summary="回滚到目标阶段并重置后续阶段"),
    _spec("stage.escalated", "task_planning", owner="runtime/task_planning",
          summary="阶段升级（超过 max_rework/max_reject 或要求重新规划）"),
    _spec("stage.unlocked", "task_planning", owner="runtime/task_planning",
          summary="阶段解锁并投递给 producer"),
    _spec("stage.awaiting_review_timeout", "task_planning", owner="runtime/task_planning",
          summary="阶段等待评审超时事件（触发评审人提醒）"),
    _spec("task.completed", "task_planning", owner="runtime/task_planning",
          summary="全部阶段通过后的任务完成投影（D-1 合流落点）"),
)

CATALOG: dict[str, EventSpec] = {spec.kind: spec for spec in _SPECS}

#: 必须先持久化再分发的控制面事件（与 ``storage.event_log.EVENT_JOURNAL_KINDS`` 必须一致）
CRITICAL_KINDS: frozenset[str] = frozenset(k for k, s in CATALOG.items() if s.critical)

#: 允许丢失的观测类事件
OBSERVABLE_KINDS: frozenset[str] = frozenset(k for k, s in CATALOG.items() if not s.critical)


def is_registered(kind: str) -> bool:
    return kind in CATALOG


def is_critical(kind: str) -> bool:
    return kind in CRITICAL_KINDS


def spec_for(kind: str) -> EventSpec | None:
    return CATALOG.get(kind)


def unregistered(kinds: "set[str] | list[str]") -> list[str]:
    """返回未登记的 kind 列表（保持输入顺序稳定，便于测试断言）。"""
    return sorted({kind for kind in kinds if kind not in CATALOG})
