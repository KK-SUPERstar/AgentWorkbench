"""多 Agent 群组会话控制器（GroupOpsMixin）。

群组 = 协作之上的薄控制器：复用 Collaboration（relay）/ DurableMessageBus /
SessionWorker / Task 预算 / EventBus，不重建 Runtime、工具执行器、Turn 状态机。

第一版发言策略为确定性轮转（round_robin），不引入大模型主持人，不依赖 Task Planner。

关键保证：

- 只有确认完成（completed）的轮次触发自动接力；失败/取消/中断/uncertain 不接力。
- 同一完成事件不会重复启动下一轮（finalizer 幂等 + 投递去重）。
- Agent 不会收到自己的输出后自触发（目标恒不等于当前发言者）。
- 用户消息优先：在下一安全执行边界（该成员当前轮次结束）优先处理。
- 暂停自动接力 ≠ 取消当前执行：pause 只停新投递，stop 才取消轮次。
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

from agent_workbench.domain.entities import AgentGroup
from agent_workbench.domain.enums import (
    CollaborationDirection,
    CollaborationMode,
    CollaborationStatus,
    TurnStatus,
)
from agent_workbench.messaging.conversations import ConversationMessage, ConversationStore
from agent_workbench.providers.errors import is_cancellation
from agent_workbench.providers.specs import model_supports_thinking
from agent_workbench.runtime.retry_context import (
    DEFAULT_BATON_RETRY_LIMIT,
    RetryContextBuilder,
    baton_retry_decision,
)
from agent_workbench.runtime.group_read import GroupReadMixin
from agent_workbench.runtime.group_review import (
    REVIEWER_A,
    REVIEWER_B,
    GateStatus,
    ReviewResult,
    ReviewVerdict,
    check_round_evidence,
    decide_reviews,
    evidence_to_payload,
    json_ready,
)
from agent_workbench.runtime.reviewer_runner import ReviewerTarget, call_reviewer
from agent_workbench.runtime.round_evidence import RoundEvidenceCollector
from agent_workbench.runtime.intent import (
    INTENT_PAUSING_SIGNALS,
    INTENT_SIGNAL_KINDS,
    INTENT_THINKING_VALUES,
    SIGNAL_LABELS,
    build_intent_ask,
    normalize_intent,
    render_intent_ask,
    render_member_intent,
)
from agent_workbench.utils.ids import new_id


# 失败重试的指数退避：第 n 次重试等待 min(上限, 基数 × 2^(n-1)) 秒。
# 单测通过 monkeypatch 置 0，避免用真实 sleep 拖慢用例。
RETRY_BACKOFF_BASE_S = 2.0
RETRY_BACKOFF_MAX_S = 30.0

# A01：群组结束原因 → Task 终态的唯一映射。
# 正常走完（验收通过 / 单发言者 / 达轮次上限）写 completed；
# 用户停止写 cancelled；失败与额度耗尽写 failed；预算阻塞写 blocked。
# 禁止把"正常完成"复用成"用户停止"的 task cancelled。
GROUP_TASK_STATUS_BY_REASON = {
    "accepted": "completed",
    "completed": "completed",
    "single_speaker": "completed",
    "max_rounds": "completed",
    "retry_exhausted": "failed",
    "failed": "failed",
    "delivery_limit": "failed",
    "collaboration_closed": "failed",
    "blocked": "blocked",
    "stopped": "cancelled",
    "cancelled": "cancelled",
    "archived": "cancelled",
    "deleted": "cancelled",
}

# 群组终态集合（与 storage.repositories.AgentGroupRepository.terminate 一致）。
GROUP_TERMINAL_STATUSES = ("stopped", "ended", "archived")


class GroupOpsMixin(GroupReadMixin):
    """群组生命周期、确定性接力推进与用户消息调度。

    查询与投影在 `runtime/group_read.py` 的 `GroupReadMixin`（A11 职责提取）；
    这里只保留写路径与接力控制。
    """

    @property
    def _conversations(self) -> ConversationStore:
        store = getattr(self, "_conversation_store", None)
        if store is None:
            store = ConversationStore(self.repo.db)
            self._conversation_store = store
        return store

    @property
    def _retry_contexts(self) -> RetryContextBuilder:
        """A02：重试/恢复共用的持久化执行输入构造器（懒建，无额外状态）。"""
        builder = getattr(self, "_retry_context_builder", None)
        if builder is None:
            builder = RetryContextBuilder(self.repo)
            self._retry_context_builder = builder
        return builder

    def _collect_round_evidence(
        self,
        group: AgentGroup,
        turn: Any,
        output: str,
        member_role: str | None,
    ) -> Any:
        evidence_map = getattr(self, "_round_evidence_by_group", None)
        if evidence_map is None:
            evidence_map = {}
            self._round_evidence_by_group = evidence_map
        previous = evidence_map.get(group.id)
        collector = RoundEvidenceCollector(self.repo)
        evidence = collector.collect(
            group=group, turn=turn, output=output, member_role=member_role,
            baseline_snapshot=previous.final_snapshot if previous is not None else {},
        )
        if evidence is None:
            return None
        evidence_map[group.id] = evidence
        self.event_bus.emit(
            "group.round_evidence", None,
            group_id=group.id, task_id=evidence.task_id,
            worker_session_id=evidence.worker_session_id,
            worker_turn_id=evidence.worker_turn_id,
            round_no=evidence.round_no, evidence=evidence_to_payload(evidence),
            gaps=list(check_round_evidence(evidence)),
        )
        return evidence

    def _has_manual_review_bindings(self, group_id: str) -> bool:
        """Gate only activates for manually selected Chat Reviewer slots.

        The runtime never infers a Worker/Reviewer A/Reviewer B binding from
        role labels or adds a reviewer automatically. A group enters the dual
        gate only when its members were explicitly configured as
        ``chat_reviewer`` with a persisted ``reviewer_a`` / ``reviewer_b`` slot.
        """
        for member in self.repo.groups.members(group_id):
            agent = self.repo.agents.get(member.agent_id or "") if member.agent_id else None
            if agent is None:
                continue
            if agent.execution_mode == "chat_reviewer" and agent.reviewer_slot in (
                "reviewer_a", "reviewer_b",
            ):
                return True
        return False

    def _reviewer_target(self, *, group_id: str, reviewer_slot: str) -> tuple[ReviewerTarget, str | None] | None:
        """Locate the persisted Chat Reviewer member bound to an A/B slot."""
        for member in self.repo.groups.members(group_id):
            session = self.repo.sessions.get(member.session_id or "") if member.session_id else None
            agent = self.repo.agents.get(member.agent_id or "") if member.agent_id else None
            if agent is None:
                continue
            if agent.execution_mode != "chat_reviewer" or agent.reviewer_slot != reviewer_slot:
                continue
            if not agent.model_config_id:
                return None, f"审核者 {reviewer_slot} 未绑定模型配置"
            model_config = self.repo.models.get(agent.model_config_id)
            if model_config is None:
                return None, f"审核者 {reviewer_slot} 的模型配置不存在"
            api_key = self.credentials.load(model_config.credential_ref) if model_config.credential_ref else None
            return (
                ReviewerTarget(
                    session_id=member.session_id,
                    agent_id=member.agent_id,
                    system_prompt=agent.system_prompt or "",
                    model_config=model_config,
                    api_key=api_key,
                ),
                None,
            )
        return None, f"群组未绑定 {reviewer_slot} 纯 Chat 审核者"

    def _build_rework_relay_body(self, group: AgentGroup, evidence: Any, gate: dict[str, Any]) -> str:
        reasons = "\n".join(f"- {reason}" for reason in gate.get("reasons", ()))
        findings = []
        for item in gate.get("findings", ()):
            loc = item.file or ""
            if item.line:
                loc = f"{loc}:{item.line}"
            findings.append(
                f"- [{item.severity}] {loc} {item.reason}"
                + (f"；需要修复：{item.required_fix}" if item.required_fix else "")
            )
        return (
            f"双审 Gate 裁决：REWORK。请根据以下驳回意见继续修改本任务，"
            f"不要重新提交审核说明，只回到代码/测试证据本身。\n\n"
            f"群组目标：{evidence.objective}\n"
            f"本轮 Worker 回复：{evidence.worker_reply}\n\n"
            f"驳回原因：\n{reasons}\n\n"
            f"阻塞发现：\n" + ("\n".join(findings) if findings else "- 无结构化 finding，见驳回原因") + "\n"
        )

    async def _run_review_gate(self, group: AgentGroup, evidence: Any) -> dict[str, Any]:
        """Run the two pure-Chat reviewers in parallel and persist their results."""
        gaps = list(check_round_evidence(evidence))
        if gaps:
            return {
                "status": GateStatus.BLOCKED.value, "reasons": tuple(gaps),
                "findings": (), "blocked_by": tuple(gaps), "pass_count": 0,
                "reports": [], "errors": {"evidence": "证据缺口，未启动审核模型"},
            }

        evidence_payload = evidence_to_payload(evidence)
        round_row = self.repo.group_reviews.create_round(
            group_id=group.id, task_id=evidence.task_id, round_no=evidence.round_no,
            worker_session_id=evidence.worker_session_id, worker_turn_id=evidence.worker_turn_id,
            evidence=evidence_payload,
        )
        round_id = round_row["id"]

        targets: dict[str, tuple[ReviewerTarget, str | None]] = {}
        errors: dict[str, str] = {}
        for slot in (REVIEWER_A, REVIEWER_B):
            target, missing = self._reviewer_target(group_id=group.id, reviewer_slot=slot)
            if missing:
                errors[slot] = missing
            elif target is not None:
                targets[slot] = target
            else:
                errors[slot] = f"审核者 {slot} 无法构造调用目标"

        async def _one(slot: str, target: ReviewerTarget) -> tuple[str, ReviewResult | None, str | None]:
            try:
                result = await call_reviewer(
                    target, evidence=evidence_payload, reviewer_id=slot, round_id=round_id,
                )
                return slot, result, None
            except Exception as exc:  # noqa: BLE001 - gate records failure as blocker
                return slot, None, str(exc)

        coros = [_one(slot, target) for slot, target in targets.items()]
        completed = await asyncio.gather(*coros) if coros else []
        results: dict[str, ReviewResult] = {}
        report_rows: list[dict[str, Any]] = []
        for slot, result, err in completed:
            if err is not None:
                errors[slot] = err
                self.repo.group_reviews.upsert_report(
                    round_id=round_id, group_id=group.id, reviewer_slot=slot,
                    reviewer_session_id=targets[slot].session_id, verdict="INVALID",
                    findings=[], summary="", raw={}, status="failed", error=err,
                )
                report_rows.append({"reviewer_slot": slot, "status": "failed", "error": err})
                continue
            if result is None:
                continue
            results[slot] = result
            self.repo.group_reviews.upsert_report(
                round_id=round_id, group_id=group.id, reviewer_slot=slot,
                reviewer_session_id=targets[slot].session_id, verdict=result.verdict.value,
                findings=[
                    {
                        "severity": item.severity, "file": item.file, "line": item.line,
                        "reason": item.reason, "required_fix": item.required_fix,
                    }
                    for item in result.findings
                ],
                summary=result.summary, raw=json_ready(dict(result.raw)),
                status="completed", error="",
            )
            report_rows.append({
                "reviewer_slot": slot, "status": "completed",
                "verdict": result.verdict.value, "findings_count": len(result.findings),
            })

        decision = decide_reviews(results.get(REVIEWER_A), results.get(REVIEWER_B), errors=errors)
        decision_payload = {
            "status": decision.status.value,
            "reasons": list(decision.reasons),
            "findings": [
                {
                    "severity": item.severity, "file": item.file, "line": item.line,
                    "reason": item.reason, "required_fix": item.required_fix,
                }
                for item in decision.findings
            ],
            "blocked_by": list(decision.blocked_by),
            "pass_count": decision.pass_count,
        }
        self.repo.group_reviews.complete_round(
            round_id, decision=decision.status.value, decision_json=decision_payload,
            status=decision.status.value, error="; ".join(errors.values()),
        )
        self.event_bus.emit(
            "group.review_decision", None, group_id=group.id, round_id=round_id,
            task_id=evidence.task_id, round_no=evidence.round_no,
            decision=decision_payload, reports=report_rows, errors=errors,
        )
        return {
            "status": decision.status.value, "reasons": tuple(decision.reasons),
            "findings": tuple(decision.findings), "blocked_by": tuple(decision.blocked_by),
            "pass_count": decision.pass_count, "reports": report_rows, "errors": errors,
            "round_id": round_id,
        }

    # ---- 创建 / 编辑 / 归档 / 删除 ----------------------------------------
    async def create_group(
        self,
        *,
        name: str,
        objective: str,
        member_session_ids: list[str],
        roles: dict[str, str] | None = None,
        workspace_path: str | None = None,
        max_rounds: int = 0,
        retry_limit: int = 5,
        handoff: str = "message",
        budget: dict[str, Any] | None = None,
    ) -> AgentGroup:
        members = list(dict.fromkeys(member_session_ids))
        if len(members) < 2:
            raise ValueError("群组至少需要两个成员（含用户）")
        if not name.strip():
            raise ValueError("群组名称不能为空")
        # 任务模式（消息当任务执行）必须有人工定义的工作区：收消息模式只需聊天，
        # 任务模式要真正读写文件/执行命令，没有工作区就无法干活。
        if handoff == "task" and not str(workspace_path or "").strip():
            raise ValueError("任务模式（handoff=task）必须指定群组工作区")
        sessions: dict[str, Any] = {}
        for session_id in members:
            session = self.repo.sessions.get(session_id)
            if session is None:
                raise KeyError(f"成员会话不存在：{session_id}")
            if session.archived:
                raise ValueError("归档会话不能加入群组")
            sessions[session_id] = session
        if self.deleting_sessions.intersection(members):
            raise ValueError("成员会话正在删除")
        role_map = dict(roles or {})

        # 载体协作：relay 模式，一个方向，链边按发言顺序建立（首棒到次棒…）。
        # 初始任务投给第一个发言成员（非 user）；全 user 时回退成员[0]。
        speakers = [sid for sid in members if role_map.get(sid) != "user"]
        initiator = speakers[0] if speakers else members[0]
        partner = next(m for m in members if m != initiator)
        collab = await self.start_collaboration(
            initiator_session_id=initiator,
            partner_session_id=partner,
            mode=CollaborationMode.RELAY.value,
            direction=CollaborationDirection.ONE_WAY.value,
            initial_task=objective,
            member_session_ids=members,
            budget=budget,
            enqueue_initial=handoff != "message",
        )
        group = AgentGroup(
            id=new_id("grp"),
            name=name.strip(),
            objective=objective.strip(),
            status="active",
            workspace_path=workspace_path,
            speak_policy="round_robin",
            handoff=handoff if handoff in ("task", "message") else "task",
            max_rounds=max(0, int(max_rounds)),
            auto_relay=True,
            collaboration_id=collab.id,
            task_id=collab.task_id,
            retry_limit=max(0, min(100, int(retry_limit))),
        )
        self.repo.groups.create(group)
        self._conversations.ensure_conversation("group", group.id, title=group.name)
        role_map = dict(roles or {})
        for index, session_id in enumerate(members):
            role = role_map.get(session_id) or ("user" if self._is_user_role(session_id, role_map) else "speaker")
            session_agent_id = sessions[session_id].agent_id
            session_agent = self.repo.agents.get(session_agent_id or "") if session_agent_id else None
            if session_agent is not None:
                if session_agent.execution_mode == "chat_reviewer":
                    if session_agent.reviewer_slot not in (REVIEWER_A, REVIEWER_B):
                        raise ValueError(f"审核者 {session_agent.name} 必须先配置 A 或 B 槽位")
                    role = session_agent.reviewer_slot
                elif role in (REVIEWER_A, REVIEWER_B):
                    raise ValueError(f"非纯 Chat 审核者不能绑定 {role} 槽位")
            self.repo.groups.add_member(group.id, session_id, role, index, agent_id=session_agent_id)
        # 建链：A→B→…（最后一棒由控制器按游标推进，不建回环边，避免自触发）。
        ordered = self.repo.groups.members(group.id)
        for index, member in enumerate(ordered):
            if index + 1 < len(ordered):
                self.repo.collab_edges.add(collab.id, member.session_id, ordered[index + 1].session_id)
        if workspace_path:
            for session_id in members:
                session = self.repo.sessions.get(session_id)
                if session is not None and not session.workspace_path:
                    session.workspace_path = workspace_path
                    self.repo.sessions.update(session)
        self._group_id_by_collab = {
            **(getattr(self, "_group_id_by_collab", None) or {}), collab.id: group.id,
        }
        # 初始任务由 start_collaboration 投递给发起会话（成员[0]），这里不重复入队。
        self.event_bus.emit(
            "group", None, status="created", group_id=group.id, name=group.name,
            collaboration_id=collab.id, members=members,
        )
        return group

    async def create_group_v3(
        self,
        *,
        name: str,
        objective: str,
        member_agent_ids: list[str],
        roles: dict[str, str] | None = None,
        workspace_path: str | None = None,
        max_rounds: int = 0,
        retry_limit: int = 5,
        handoff: str = "message",
        budget: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """V3 群组创建：成员锚定 Agent 身份（G02），每个成员获得**群组会话专属
        执行上下文**（G05/G06/G07：模型历史按上下文隔离，绝不污染成员任务会话）。

        handoff：task（消息当任务轮跑工具）/ message（会话式收消息自然回复）。
        与 create_group（legacy：成员=任务会话）并存；旧路径保留兼容。
        """
        from agent_workbench.domain.entities import GroupSession, Session

        members = list(dict.fromkeys(member_agent_ids))
        if len(members) < 1:
            raise ValueError("群组至少需要一个 Agent 成员")
        if not name.strip():
            raise ValueError("群组名称不能为空")
        # 任务模式必须有人工定义的工作区（与 create_group 同一规则）。
        if handoff == "task" and not str(workspace_path or "").strip():
            raise ValueError("任务模式（handoff=task）必须指定群组工作区")
        agents: dict[str, Any] = {}
        for agent_id in members:
            agent = self.repo.agents.get(agent_id)
            if agent is None:
                raise KeyError(f"员工不存在：{agent_id}")
            if not agent.enabled or agent.archived:
                raise ValueError(f"员工未启用：{agent.name}")
            agents[agent_id] = agent
        # 群组会话：一次具体协作的独立工作区与状态。
        group_session = GroupSession(
            id=new_id("gse"),
            group_id="",  # 先建 group 再回填
            title=name.strip(),
            objective=objective.strip(),
            workspace_path=workspace_path,
            status="active",
            max_rounds=max(0, int(max_rounds)),
        )
        group = AgentGroup(
            id=new_id("grp"),
            name=name.strip(),
            objective=objective.strip(),
            status="active",
            workspace_path=workspace_path,
            speak_policy="round_robin",
            handoff=handoff if handoff in ("task", "message") else "task",
            max_rounds=max(0, int(max_rounds)),
            auto_relay=True,
            retry_limit=max(0, min(100, int(retry_limit))),
        )
        self.repo.groups.create(group)
        group_session.group_id = group.id
        self.repo.groups.create_group_session(group_session)

        # 每成员专属执行上下文：独立 session（context_kind='group_member'），
        # workspace 绑定群组/群组会话；成员任务会话的 SDK 历史与 workspace 不受影响。
        contexts: list[str] = []
        member_rows: list[dict[str, Any]] = []
        for index, agent_id in enumerate(members):
            agent = agents[agent_id]
            role = (roles or {}).get(agent_id) or "speaker"
            if role == "user":
                # 真人用户不是 Agent：员工的 user 角色一律归一为 speaker，
                # 真人通过群组会话发言（消息作者用真人身份）。
                role = "speaker"
            if agent.execution_mode == "chat_reviewer" and agent.reviewer_slot not in (
                REVIEWER_A, REVIEWER_B,
            ):
                raise ValueError(f"审核者 {agent.name} 必须先配置 A 或 B 槽位")
            if agent.execution_mode == "chat_reviewer":
                role = agent.reviewer_slot
            elif role in (REVIEWER_A, REVIEWER_B):
                raise ValueError(f"非纯 Chat 审核者不能绑定 {role} 槽位")
            # G1 统一执行上下文创建：群组成员会话必须走 SessionService.create_session
            # （模型快照/路线校验/workspace 解析/权限提升闸门/worker 注册/事件），
            # 禁止直接构造 Session 绕过统一业务服务。
            from agent_workbench.application.services.model import ModelService
            from agent_workbench.application.services.session import SessionService

            member_service = SessionService(
                repo=self.repo, models=ModelService(
                    repo=self.repo, event_bus=self.event_bus),
                event_bus=self.event_bus,
                runtime=self,
            )
            member_workspace = (
                None if agent.execution_mode == "chat_reviewer" else workspace_path
            )
            session = member_service.create_session(
                name=f"{agent.name} · {group_session.title}",
                agent_id=agent_id,
                workspace_path=member_workspace,
                system_prompt=agent.system_prompt,
                permissions=None,  # 按 agent 默认 + 提权闸门统一计算
                context_kind="group_member",
                parent_group_session_id=group_session.id,
                adapter_type=agent.adapter_type,
            )
            self.repo.groups.add_member(group.id, session.id, role, index, agent_id=agent_id)
            contexts.append(session.id)
            member_rows.append({
                "agent_id": agent_id, "agent_name": agent.name,
                "role": role, "context_session_id": session.id,
            })
        # V3.4：会话开始时快照成员名单；之后改 Group 成员只影响新会话（G12 同理）。
        # 必须在 start_collaboration 之前完成，避免与协作唤醒的 DB 争用。
        # 会话 ref 必须是群组 id：群组可含多个 GroupSession，时间线按群组共享。
        self._conversations.ensure_conversation("group", group.id, title=group_session.title)
        self.repo.groups.snapshot_group_session_members(
            group_session.id,
            [
                {
                    "agent_id": m["agent_id"], "role": m["role"],
                    "sequence": index, "permission": "{}",
                    "context_id": m["context_session_id"],
                }
                for index, m in enumerate(member_rows)
                if m["agent_id"]
            ],
        )
        self.repo.groups.set_run_state(group_session.id, "running")
        reviewer_contexts = [
            c for c, r in zip(contexts, member_rows)
            if r["role"] in (REVIEWER_A, REVIEWER_B) and r["agent_id"]
        ]
        speakers = [
            c for c, r in zip(contexts, member_rows)
            if r["role"] not in ("user", REVIEWER_A, REVIEWER_B) and r["agent_id"]
        ]
        if not speakers:
            raise ValueError("群组至少需要一个可执行的 Worker 成员")
        # 普通单成员群组只建执行上下文；但 1 Worker + A/B 的 Gate 群组仍需要一条
        # RUNNING 协作载体和 task_id，否则 Worker 完成事件无法反查群组并触发 Gate。
        if len(speakers) < 2 and not (len(speakers) == 1 and reviewer_contexts):
            # 单成员群组也要有可读的群组时间线，ref 同样是 group.id。
            self._conversations.ensure_conversation("group", group.id, title=group_session.title)
            self.event_bus.emit(
                "group", None, status="created", group_id=group.id, name=group.name,
                member_agent_ids=members, single_member=True,
            )
            return {
                "group": group, "group_session": group_session,
                "members": member_rows,
            }
        initiator = speakers[0]
        if len(speakers) >= 2:
            partner = next((c for c in speakers if c != initiator), initiator)
        else:
            partner = reviewer_contexts[0]
        collab = await self.start_collaboration(
            initiator_session_id=initiator,
            partner_session_id=partner,
            mode=CollaborationMode.RELAY.value,
            direction=CollaborationDirection.ONE_WAY.value,
            initial_task=objective,
            member_session_ids=contexts,
            budget=budget,
            enqueue_initial=group.handoff != "message",
        )
        group.collaboration_id = collab.id
        group.task_id = collab.task_id
        self.repo.groups.update(group)
        ordered = [
            member for member in self.repo.groups.members(group.id)
            if member.role not in ("user", REVIEWER_A, REVIEWER_B) and member.session_id
        ]
        for index, member in enumerate(ordered[:-1]):
            self.repo.collab_edges.add(collab.id, member.session_id, ordered[index + 1].session_id)
        self.event_bus.emit(
            "group", None, status="created", group_id=group.id, name=group.name,
            collaboration_id=collab.id, member_agent_ids=members,
        )
        return {
            "group": group, "group_session": group_session,
            "members": member_rows,
        }

    def _is_user_role(self, session_id: str, role_map: dict[str, str]) -> bool:
        return role_map.get(session_id) == "user"

    def set_member_policy(
        self,
        group_id: str,
        session_id: str,
        *,
        permissions: dict[str, bool] | None = None,
        allow: list[str] | None = None,
        deny: list[str] | None = None,
        stage_roles: dict[str, Any] | None = None,
        expires_at: str | None = None,
    ) -> dict[str, Any]:
        """26：群组范围内人工定义某成员的工具执行能力。

        权限可"放大"会话权限（临时、仅群组内生效，不写回会话表）；
        allow/deny 复用 tool_policy 白名单语义；expires_at 到期后自动失效。
        """
        group = self.repo.groups.get(group_id)
        if group is None:
            raise KeyError("群组不存在")
        if session_id not in self.repo.groups.member_session_ids(group_id):
            raise ValueError("成员不属于该群组")
        from agent_workbench.runtime.verification import validate_stage_roles_policy

        role_error = validate_stage_roles_policy(stage_roles)
        if role_error:
            raise ValueError(role_error)
        self.repo.groups.set_member_policy(
            group_id, session_id,
            permissions=permissions, allow=allow, deny=deny,
            stage_roles=stage_roles, expires_at=expires_at,
        )
        self.event_bus.emit(
            "group", None, status="member_policy_updated", group_id=group_id,
            member_session_id=session_id,
        )
        return self.repo.groups.get_member_policy(group_id, session_id) or {}

    def set_member_intents(self, group_id: str, intents: dict[str, Any]) -> dict[str, Any]:
        """26：群组人工定义的成员分工（群组目标之外，每成员各自的职责/交付物）。

        结构化意图（Structured Intent）：值可以是 legacy 纯字符串，也可以是对象
        ``{role, goal, scope, done_criteria, handoff_rule, thinking}``；纯字符串
        原样保留（向后兼容既有数据与读模型），结构化对象归一化后落库。
        ``thinking=high`` 仅在成员已绑定模型且该模型明确不支持时拒绝；模型尚未
        绑定/无法判定（None）时允许先保存，运行期按能力兜底降级。
        """
        group = self.repo.groups.get(group_id)
        if group is None:
            raise KeyError("群组不存在")
        member_ids = set(self.repo.groups.member_session_ids(group_id))
        unknown = set(intents) - member_ids
        if unknown:
            raise ValueError(f"成员不属于该群组：{sorted(unknown)}")
        cleaned: dict[str, Any] = {}
        # 意图 warning 升级门槛：默认仍兼容 legacy 字符串；当运营方确认存量数据
        # 已清零（审计 warning 连续为 0）后，可设 AGENT_WORKBENCH_INTENT_REQUIRE_STRUCTURED=1
        # 把 legacy 字符串提交从 warning 升为 400，避免它成为永久逃生舱。
        strict = os.environ.get("AGENT_WORKBENCH_INTENT_REQUIRE_STRUCTURED", "").strip().lower() in (
            "1", "true", "yes", "on",
        )
        for sid, raw in intents.items():
            if strict and isinstance(raw, str) and raw.strip():
                raise ValueError(
                    "成员意图必须提交结构化对象（goal + done_criteria）；"
                    "legacy 字符串已被 AGENT_WORKBENCH_INTENT_REQUIRE_STRUCTURED 禁用"
                )
            if isinstance(raw, dict) and "thinking" in raw:
                requested = str(raw.get("thinking") or "").strip().lower() or "off"
                if requested not in INTENT_THINKING_VALUES:
                    raise ValueError("成员意图 thinking 只能是 off 或 high")
            normalized = normalize_intent(raw)
            if (
                isinstance(normalized, dict)
                and normalized.get("thinking") == "high"
                and not self._member_model_can_think_deeply(sid)
            ):
                session = self.repo.sessions.get(sid) if getattr(self.repo, "sessions", None) else None
                label = session.name if session else sid
                raise ValueError(
                    f"成员「{label}」当前绑定的模型不支持深度思考，不能设置 thinking=high；"
                    "请关闭深度思考或更换为支持该能力的模型"
                )
            if normalized:
                cleaned[sid] = normalized
        self.repo.groups.set_member_intents(group_id, cleaned)
        self.event_bus.emit(
            "group", None, status="member_intents_updated", group_id=group_id,
            count=len(cleaned),
        )
        return cleaned

    def _member_model_can_think_deeply(self, session_id: str) -> bool:
        """保存校验：只有「已绑模型且明确不支持」才拒绝，未知/未绑不阻断。

        Returns True when the member may save ``thinking=high`` (supported or
        unknown/unbound), False only when a bound model explicitly cannot think.
        """
        sessions = getattr(self.repo, "sessions", None)
        models = getattr(self.repo, "models", None)
        if sessions is None or models is None:
            return True
        session = sessions.get(session_id)
        if session is None:
            return True
        model = models.get(getattr(session, "model_config_id", "") or "")
        if model is None:
            return True
        return model_supports_thinking(model) is not False

    # ---- 结构化意图信号（blocked / need_info / handoff） -----------------
    def record_intent_signal(
        self,
        group_id: str,
        session_id: str,
        turn_id: str | None,
        kind: str,
        reason: str = "",
        details: Any = None,
    ) -> dict[str, Any]:
        """成员显式上报意图状态。

        - ``blocked`` / ``need_info``：记录信号 + 写入群组时间线 + 暂停自动接力，
          等待人工处理（resume 时统一 resolve）；不会再被当作成功轮次机械接力。
        - ``handoff``：仅声明"这一棒交接给下一位"，记录信号与事件，不暂停。
        """
        if kind not in INTENT_SIGNAL_KINDS:
            return {"status": "error", "error": f"未知意图状态：{kind}"}
        group = self.repo.groups.get(group_id)
        if group is None:
            return {"status": "error", "error": "群组不存在"}
        if group.status != "active":
            return {"status": "denied", "error": f"群组状态为 {group.status}，不能上报意图状态"}
        if session_id not in set(self.repo.groups.member_session_ids(group_id)):
            return {"status": "denied", "error": "当前会话不是该群组成员"}
        clean_reason = (reason or "").strip()[:1000]
        signal = self.repo.groups.add_intent_signal(
            group_id=group_id, session_id=session_id, turn_id=turn_id,
            kind=kind, reason=clean_reason, details=details,
        )
        member = self.repo.sessions.get(session_id)
        member_name = member.name if member else session_id
        label = SIGNAL_LABELS.get(kind, kind)
        text = f"成员 {member_name} 报告{label}" + (f"：{clean_reason}" if clean_reason else "")
        signal_id = signal["id"]
        message = self._append_round_system_message(
            group, text, kind="intent",
            extra_metadata={
                "signal_id": signal_id, "signal_kind": kind,
                "session_id": session_id, "reason": clean_reason,
            },
        )
        paused = False
        if kind in INTENT_PAUSING_SIGNALS and group.status == "active":
            # 暂停自动接力：当前轮次跑完后不再派下一棒，等待人工 resume。
            group.auto_relay = False
            group.status = "paused"
            self.repo.groups.update(group)
            if group.collaboration_id:
                self.pause_collaboration(group.collaboration_id)
            paused = True
            self.event_bus.emit("group", None, status="paused", group_id=group_id)
        self.event_bus.emit(
            "group", None, status=f"intent_{kind}", group_id=group_id,
            member_session_id=session_id, signal_id=signal_id, signal_kind=kind,
            reason=clean_reason, turn_id=turn_id, paused=paused,
            message_id=message.id if message is not None else None,
        )
        return {
            "status": "ok", "signal_id": signal_id, "kind": kind,
            "paused": paused, "label": label,
        }

    def _resolve_open_intent_signals(self, group_id: str, *, by: str = "user") -> int:
        """resolve 该群组所有 open 的意图信号；返回处理条数。"""
        try:
            resolved = self.repo.groups.resolve_intent_signals(group_id, resolved_by=by)
        except Exception:  # noqa: BLE001
            return 0
        if resolved:
            self.event_bus.emit(
                "group", None, status="intent_signals_resolved", group_id=group_id,
                count=resolved, resolved_by=by,
            )
        return resolved

    def update_group(self, group_id: str, *, name: str | None = None, objective: str | None = None,
                     speak_policy: str | None = None, max_rounds: int | None = None,
                     retry_limit: int | None = None,
                     auto_relay: bool | None = None) -> AgentGroup:
        group = self.repo.groups.get(group_id)
        if group is None:
            raise KeyError("群组不存在")
        if group.status == "archived":
            raise ValueError("已归档群组不能编辑，请先取消归档")
        collab = self.repo.collaborations.get(group.collaboration_id) if group.collaboration_id else None
        busy = collab is not None and collab.status == CollaborationStatus.RUNNING.value
        if busy:
            # 运行中最多允许调整目标文案；结构性变更要求空闲。
            if objective is not None:
                group.objective = objective.strip()
        else:
            if name is not None:
                group.name = name.strip()
            if objective is not None:
                group.objective = objective.strip()
            if speak_policy is not None:
                if speak_policy not in ("round_robin", "by_member"):
                    raise ValueError("发言策略必须是 round_robin 或 by_member")
                group.speak_policy = speak_policy
            if max_rounds is not None:
                group.max_rounds = max(0, int(max_rounds))
            if retry_limit is not None:
                group.retry_limit = max(0, min(100, int(retry_limit)))
            if auto_relay is not None:
                group.auto_relay = bool(auto_relay)
        self.repo.groups.update(group)
        self.event_bus.emit("group", None, status="updated", group_id=group.id)
        return group

    def set_group_routes(
        self, group_id: str, routes: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        group = self.repo.groups.get(group_id)
        if group is None:
            raise KeyError("群组不存在")
        if group.status == "archived":
            raise ValueError("已归档群组不能修改传递编排")
        member_ids = set(self.repo.groups.member_session_ids(group_id))
        normalized: list[dict[str, Any]] = []
        claimed_sources: set[str] = set()
        for item in routes:
            source = str(item.get("source_session_id") or "").strip()
            target = str(item.get("target_session_id") or "").strip()
            direction = str(item.get("direction") or "one_way").strip()
            if source not in member_ids or target not in member_ids:
                raise ValueError("传递线路两端必须都是当前群组成员")
            if source == target:
                raise ValueError("传递线路不能指向自己")
            if direction not in ("one_way", "two_way"):
                raise ValueError("传递方向必须是 one_way 或 two_way")
            occupied = {source, target} if direction == "two_way" else {source}
            if occupied.intersection(claimed_sources):
                raise ValueError("同一来源成员只能指定一个接收方")
            claimed_sources.update(occupied)
            normalized.append({
                "source_session_id": source,
                "target_session_id": target,
                "direction": direction,
                "header_text": str(item.get("header_text") or "").strip()[:2000],
                "footer_text": str(item.get("footer_text") or "").strip()[:2000],
            })
        self.repo.groups.replace_routes(group_id, normalized)
        self.event_bus.emit(
            "group", None, status="routes_updated", group_id=group_id,
            route_count=len(normalized),
        )
        return self.repo.groups.routes(group_id)

    def archive_group(self, group_id: str, reason: str = "用户归档群组") -> None:
        group = self.repo.groups.get(group_id)
        if group is None:
            raise KeyError("群组不存在")
        if group.status in GROUP_TERMINAL_STATUSES:
            # 已终态：只补归档标记，不再改写协作 / Task 终态。
            group.status = "archived"
            group.ended_reason = reason
            group.auto_relay = False
            self.repo.groups.update(group)
            self.event_bus.emit("group", None, status="archived", group_id=group_id, reason=reason)
            return
        self._terminate_group(
            group, reason, status="archived", task_status="cancelled",
        )

    # ---- 编排器状态机（V3.4：只调度不执行） ------------------------------
    def _group_id_for_group_session(self, group_session_id: str) -> str | None:
        """F-03：group_sessions.id → agent_groups.id，供编排器事件同时携带 group_id。"""
        row = self.repo.db.query_one(
            "SELECT group_id FROM group_sessions WHERE id=?", (group_session_id,)
        )
        return str(row["group_id"]) if row is not None and row["group_id"] else None

    def orchestrator_advance(self, group_session_id: str, *, next_member: str | None = None) -> dict[str, Any]:
        """轮次推进：选下一位发言者并持久化运行状态（幂等键=群组会话+轮次+成员）。"""
        state = self.repo.groups.get_run_state(group_session_id)
        if state is None:
            raise KeyError("群组会话不存在")
        member = next_member or state["next_member"]
        if member is None:
            members = self.repo.groups.snapshot_members(group_session_id)
            speakers = [m["agent_id"] for m in members if m.get("role") != "user"]
            member = speakers[0] if speakers else None
        round_no = int(state["current_round"]) + 1
        self.repo.groups.set_run_state(
            group_session_id, "running", current_round=round_no, next_member=member,
        )
        self.event_bus.emit(
            "group.round_advanced", None, group_session_id=group_session_id,
            group_id=self._group_id_for_group_session(group_session_id),
            round_no=round_no, next_member=member,
        )
        return {"state": "running", "current_round": round_no, "next_member": member}

    def orchestrator_pause(self, group_session_id: str, reason: str = "人工暂停") -> dict[str, Any]:
        state = self.repo.groups.get_run_state(group_session_id)
        if state is None:
            raise KeyError("群组会话不存在")
        self.repo.groups.set_run_state(group_session_id, "paused")
        self.event_bus.emit(
            "group.paused", None, group_session_id=group_session_id,
            group_id=self._group_id_for_group_session(group_session_id), reason=reason,
        )
        return {"state": "paused"}

    def orchestrator_complete(self, group_session_id: str, verdict: str = "pass") -> dict[str, Any]:
        state = self.repo.groups.get_run_state(group_session_id)
        if state is None:
            raise KeyError("群组会话不存在")
        self.repo.groups.set_run_state(group_session_id, "completed")
        self.event_bus.emit(
            "group.task_completed", None, group_session_id=group_session_id,
            group_id=self._group_id_for_group_session(group_session_id), verdict=verdict,
        )
        return {"state": "completed", "verdict": verdict}

    def delete_group(self, group_id: str) -> None:
        group = self.repo.groups.get(group_id)
        if group is None:
            raise KeyError("群组不存在")
        if group.status not in GROUP_TERMINAL_STATUSES:
            # 先按"用户停止"收口协作 / Task / 投递，再删群组行；
            # 否则删掉群组后协作与任务会永远挂在 running。
            self._terminate_group(
                group, "群组删除", status="stopped", task_status="cancelled",
            )
        self.repo.groups.delete(group_id)
        self.event_bus.emit("group", None, status="deleted", group_id=group_id)

    # ---- 成员管理 --------------------------------------------------------
    def add_member(self, group_id: str, session_id: str, role: str = "speaker",
                   agent_id: str | None = None) -> None:
        group = self.repo.groups.get(group_id)
        if group is None:
            raise KeyError("群组不存在")
        if group.status == "archived":
            raise ValueError("已归档群组不能添加成员")
        session = self.repo.sessions.get(session_id)
        if session is None:
            raise KeyError("成员会话不存在")
        if session.archived:
            raise ValueError("归档会话不能加入群组")
        if session_id in self.repo.groups.member_session_ids(group_id):
            raise ValueError("该会话已在群组中")
        agent = self.repo.agents.get(agent_id or session.agent_id or "") if agent_id or session.agent_id else None
        if agent is not None:
            if agent.execution_mode == "chat_reviewer":
                if agent.reviewer_slot not in (REVIEWER_A, REVIEWER_B):
                    raise ValueError(f"审核者 {agent.name} 必须先配置 A 或 B 槽位")
                role = agent.reviewer_slot
            elif role in (REVIEWER_A, REVIEWER_B):
                raise ValueError(f"非纯 Chat 审核者不能绑定 {role} 槽位")
        members = self.repo.groups.members(group_id)
        speak_order = max((m.speak_order for m in members), default=-1) + 1
        self.repo.groups.add_member(group_id, session_id, role, speak_order, agent_id=agent.id if agent else None)
        if group.workspace_path and not session.workspace_path:
            session.workspace_path = group.workspace_path
            self.repo.sessions.update(session)
        self.ensure_worker(session_id)
        collab = self.repo.collaborations.get(group.collaboration_id) if group.collaboration_id else None
        if collab is not None:
            last = members[-1].session_id if members else None
            if last is not None:
                self.repo.collab_edges.add(collab.id, last, session_id)
            self.event_bus.emit(
                "collaboration", session_id, status="member_added", collaboration_id=collab.id,
            )
        self.event_bus.emit("group", None, status="member_added", group_id=group_id,
                            member_session_id=session_id, role=role)

    def remove_member(self, group_id: str, session_id: str) -> None:
        group = self.repo.groups.get(group_id)
        if group is None:
            raise KeyError("群组不存在")
        worker = self.workers.get(session_id)
        if worker is not None and worker.current_turn_id:
            turn = self.repo.turns.get(worker.current_turn_id)
            if turn is not None and (turn.collaboration_id == group.collaboration_id):
                raise ValueError("该成员正在执行群组轮次，不能移除")
        self.repo.groups.remove_member(group_id, session_id)
        self.repo.groups.remove_routes_for_member(group_id, session_id)
        pending = self.repo.deliveries.cancel_pending_for_recipients(
            [session_id], "成员已移出群组，待执行投递取消"
        )
        cancelled = len(pending)
        collab = self.repo.collaborations.get(group.collaboration_id) if group.collaboration_id else None
        if collab is not None:
            self.repo.collab_edges.clear(collab.id)
            members = [m for m in self.repo.groups.members(group_id) if m.role != "user"]
            for index, member in enumerate(members):
                if index + 1 < len(members):
                    self.repo.collab_edges.add(collab.id, member.session_id, members[index + 1].session_id)
        self.event_bus.emit("group", None, status="member_removed", group_id=group_id,
                            member_session_id=session_id, cancelled_deliveries=cancelled)
        for item in pending:
            # 前端按 message_id 定位消息；没有它就只能整条丢弃这张取消帧。
            message_id = item.get("message_id")
            conversation_id = None
            if message_id:
                message = self._conversations.get(message_id)
                if message is not None:
                    conversation_id = message.conversation_id
                self._conversations.update_status(message_id, "cancelled")
            self.event_bus.emit(
                "message.cancelled", None, group_id=group_id,
                member_session_id=session_id, delivery_id=item.get("delivery_id"),
                message_id=message_id, conversation_id=conversation_id,
                cancelled=cancelled, reason="成员移除",
            )

    def reorder_members(self, group_id: str, ordered_session_ids: list[str]) -> None:
        group = self.repo.groups.get(group_id)
        if group is None:
            raise KeyError("群组不存在")
        current = self.repo.groups.member_session_ids(group_id)
        if sorted(ordered_session_ids) != sorted(current):
            raise ValueError("发言顺序必须包含全部现有成员，且不能重复")
        self.repo.groups.reorder(group_id, ordered_session_ids)
        collab = self.repo.collaborations.get(group.collaboration_id) if group.collaboration_id else None
        if collab is not None:
            self.repo.collab_edges.clear(collab.id)
            members = self.repo.groups.members(group_id)
            for index, member in enumerate(members):
                if index + 1 < len(members):
                    self.repo.collab_edges.add(collab.id, member.session_id, members[index + 1].session_id)
        self.event_bus.emit("group", None, status="reordered", group_id=group_id)

    def set_group_workspace(
        self,
        group_id: str,
        workspace_path: str | None,
        *,
        repo_root: str | None = None,
        repo_required: bool | None = None,
    ) -> AgentGroup:
        """G2：群组工作区切换——一致性下发成员（禁止只改群组展示字段）。

        - 解析 + 校验目录（复用 SessionService 的 resolve_workspace）；
        - 成员会话工作区、write/terminal 授权同步切换；
        - 运行中任务（成员繁忙）拒绝切换（先完成或取消）。
        """
        group = self.repo.groups.get(group_id)
        if group is None:
            raise KeyError("群组不存在")
        # 运行中保护：任一成员会话繁忙 → 拒绝切换
        for session_id in self.repo.groups.member_session_ids(group_id):
            session = self.repo.sessions.get(session_id)
            if session is not None and session.status in ("running", "waiting"):
                raise ValueError("存在运行中的成员任务，禁止切换群组工作区（先完成或取消）")
        from agent_workbench.application.services.model import ModelService
        from agent_workbench.application.services.session import SessionService

        service = SessionService(
            repo=self.repo,
            models=ModelService(repo=self.repo, event_bus=self.event_bus),
            event_bus=self.event_bus,
            runtime=self,
        )
        required = bool(group.repo_required if repo_required is None else repo_required)
        effective_repo = repo_root if repo_root is not None else getattr(group, "repo_root", None)
        if required or repo_root:
            from agent_workbench.runtime.push_gate import validate_repo_mapping
            try:
                ws_path, root_path = validate_repo_mapping(
                    workspace_path or group.workspace_path, effective_repo or workspace_path, required,
                )
            except ValueError as exc:
                raise ValueError(str(exc)) from exc
            if root_path is not None:
                effective_repo = str(root_path)
            if not workspace_path and ws_path is not None:
                workspace_path = str(ws_path)
        group.workspace_path = workspace_path
        group.repo_root = effective_repo if effective_repo else None
        group.repo_required = required
        # 成员会话工作区同步（各自 revoke 旧工作区授权、绑定新工作区）
        for session_id in self.repo.groups.member_session_ids(group_id):
            session = self.repo.sessions.get(session_id)
            if session is None:
                continue
            if workspace_path:
                service.set_session_workspace(session_id, workspace_path)
            else:
                session.workspace_path = None
                self.repo.sessions.update(session)
        self.repo.groups.update(group)
        if getattr(group, "task_id", None):
            try:
                task = self.repo.tasks.get(group.task_id)
                if task is not None:
                    self.repo.tasks.set_repo_mapping(
                        group.task_id,
                        repo_root=group.repo_root,
                        repo_required=bool(group.repo_required),
                        push_remote=getattr(task, "push_remote", None) or "origin",
                        push_branch=getattr(task, "push_branch", None),
                    )
            except Exception:  # noqa: BLE001 - mapping sync is best effort
                pass
        self.event_bus.emit("group", None, status="workspace_changed", group_id=group_id,
                            workspace_path=workspace_path, repo_root=group.repo_root,
                            repo_required=bool(group.repo_required))
        return group

    # ---- 用户消息与 @指定成员 ---------------------------------------------
    async def send_group_message(
        self,
        group_id: str,
        sender_session_id: str,
        text: str,
        mention_session_ids: list[str] | None = None,
        client_message_id: str | None = None,
        mode: str = "safe",
    ) -> dict[str, Any]:
        group = self.repo.groups.get(group_id)
        if group is None:
            return {"status": "error", "error": "群组不存在"}
        if group.status != "active":
            return {"status": "denied", "error": f"群组状态为 {group.status}，不能发言"}
        member_rows = self.repo.groups.members(group_id)
        members = {m.session_id for m in member_rows if m.session_id}
        reviewer_sessions = {
            m.session_id for m in member_rows
            if m.role in (REVIEWER_A, REVIEWER_B) and m.session_id
        }
        is_real_user = sender_session_id.startswith("user:")
        if not is_real_user and sender_session_id not in members:
            return {"status": "denied", "error": "发送者不在群组中"}
        if not text.strip():
            return {"status": "denied", "error": "消息不能为空"}
        if sender_session_id in self.deleting_sessions:
            return {"status": "denied", "error": "会话正在删除"}

        mentions = list(dict.fromkeys(mention_session_ids or []))
        if any(session_id in reviewer_sessions for session_id in mentions):
            return {"status": "denied", "error": "纯 Chat 审核者由 Gate 自动调用，不能人工 @ 派发"}
        if mentions:
            targets = [m for m in mentions if m in members and m != sender_session_id]
            if not targets:
                return {"status": "denied", "error": "@ 的目标必须是群组内其他成员"}
        else:
            targets = [self._next_speaker(group_id, sender_session_id)]

        # 统一消息内核：先补齐旧群组历史，再落库用户消息（source_turn_id 恒为 null）。
        conversation_id = self._conversations.ensure_conversation(
            "group", group_id, title=group.name
        )
        self._backfill_if_needed(group)
        message, created = self._conversations.append(
            conversation_id,
            sender_id=sender_session_id,
            sender_type="user",
            content=text,
            source_session_id=sender_session_id,
            client_message_id=client_message_id,
            status="created",
            metadata={"mentions": targets} if targets else None,
        )
        if not created:
            # 客户端重试：同一条消息不重复投递，直接返回既有结果。
            return {
                "status": "duplicate",
                "message_id": message.id,
                "sequence": message.sequence,
                "delivered": 0,
                "targets": [],
            }

        self.event_bus.emit(
            "message.created", None, conversation_id=conversation_id,
            message_id=message.id, sequence=message.sequence, sender_type="user",
        )

        # G3：接力运行中的人工插话不新开一条执行链，进队列等下一个安全边界。
        running = self._running_group_speaker(group)
        # 没有在跑的轮次、但上一棒投递还压在队列里（turn 边界空窗）：此时
        # "立即打断"没有可打断的对象，改成排队，避免再开一条并行链。
        mid_hop = (
            running is None
            and mode == "interrupt"
            and self._has_pending_group_delivery(group)
        )
        if mid_hop:
            self.event_bus.emit(
                "group", None, status="interjection_deferred", group_id=group.id,
                message_id=message.id, reason="no_running_turn",
            )
        if running is not None or mid_hop:
            if mode != "interrupt" or mid_hop:
                from agent_workbench.domain.entities import GroupInterjection
                from agent_workbench.utils.ids import new_id

                item = GroupInterjection(
                    id=new_id("gij"),
                    group_id=group.id,
                    sender_id=sender_session_id,
                    content=text,
                    message_id=message.id,
                    mention_session_ids=tuple(targets),
                    mode="safe",
                )
                self.repo.groups.add_interjection(item)
                self.event_bus.emit(
                    "group", None, status="interjection_queued", group_id=group.id,
                    interjection_id=item.id, message_id=message.id,
                    running_session_id=running, mentions=targets,
                )
                return {
                    "status": "queued_interjection",
                    "interjection_id": item.id,
                    "message_id": message.id,
                    "sequence": message.sequence,
                    "delivered": 0,
                    "targets": [],
                    "running_session_id": running,
                    "boundary": (
                        "当前 Agent 轮次结束后优先处理" if running is not None
                        else "下一棒开始前优先合并"
                    ),
                }
            self.workers[running].stop_current()
            self.event_bus.emit(
                "group", None, status="interjection_interrupt", group_id=group.id,
                interrupted_session_id=running, message_id=message.id,
            )

        # 用户消息优先：在发送者会话的下一安全执行边界优先处理。
        # 人类用户（role=user）不跑模型轮次，只落群组时间线并把消息派给成员；
        # 否则会给用户会话也开一个 turn，和成员的接力 turn 形成双重派发。
        sender_member = next(
            (m for m in self.repo.groups.members(group.id) if m.session_id == sender_session_id),
            None,
        )
        is_real_user = sender_session_id.startswith("user:") or (
            sender_member is not None and sender_member.role == "user"
        )
        if not is_real_user:
            self.ensure_worker(sender_session_id).enqueue_user(
                text, collaboration_id=group.collaboration_id
            )
        # @ 临时插入：被 @ 的成员只补一次发言，完成后回到"本轮本该轮到的人"。
        resume = self._next_speaker(group.id, sender_session_id)
        explicit_mentions = bool(mention_session_ids)
        delivered = 0
        delivery_ids: list[str] = []

        # handoff=message：用户首条也走会话式注入——消息进入首棒成员会话聊天流，
        # 成员像"收到消息"一样自然回复（不强制任务工具轮）。
        if group.handoff == "message" and not explicit_mentions:
            for target in targets:
                if target is None:
                    continue
                self._conversations.ensure_conversation(
                    "task", target, title=f"群组对话 · {group.name}",
                )
                self._conversations.append(
                    "task:" + target,
                    sender_id=sender_session_id,
                    sender_type="user",
                    content=text,
                    source_session_id=sender_session_id,
                    status="created",
                    metadata={"group_chat": group.id, "handoff": "message"},
                )
                self.ensure_worker(target).enqueue_user(
                    text, collaboration_id=group.collaboration_id,
                )
                delivered += 1
            self._conversations.update_status(message.id, "delivered")
            self.event_bus.emit(
                "group", None, status="message_chat", group_id=group.id,
                sender_session_id=sender_session_id, targets=targets,
                message_id=message.id, handoff="message",
            )
            return {
                "status": "queued",
                "delivered": delivered,
                "targets": targets,
                "message_id": message.id,
                "sequence": message.sequence,
                "delivery_ids": [],
                "interrupted": False,
                "handoff": "message",
            }

        for target in targets:
            if target is None:
                continue
            delivery, reason = await self.bus.enqueue(
                collaboration_id=group.collaboration_id,
                sender_session_id=sender_session_id,
                recipient_session_id=target,
                body=self._group_context_header(group, sender_session_id, target=target) + text,
                source_turn_id=None,
                causation_id=(
                    f"mention:{group.id}:{resume}"
                    if explicit_mentions and resume and resume != target
                    else None
                ),
                task_id=group.task_id,
                chain_depth=1,
                trace_id=f"group:{group.id}:user",
                correlation_id=f"group:{group.id}",
                message_id=message.id,
            )
            if delivery is not None:
                delivered += 1
                delivery_ids.append(delivery.id)
                self._conversations.attach_delivery(
                    message.id, delivery.id, target_session_id=target
                )
        if delivered:
            self._conversations.update_status(message.id, "delivered")
            self.event_bus.emit(
                "message.delivered", None, conversation_id=conversation_id,
                message_id=message.id, sequence=message.sequence, delivered=delivered,
            )
        self.event_bus.emit(
            "group", None, status="message", group_id=group.id, sender_session_id=sender_session_id,
            mentions=targets, delivered=delivered, message_id=message.id,
            sequence=message.sequence,
        )
        return {
            "status": "queued",
            "delivered": delivered,
            "targets": targets,
            "message_id": message.id,
            "sequence": message.sequence,
            "delivery_ids": delivery_ids,
            "interrupted": running is not None and mode == "interrupt",
        }

    def _group_context_header(
        self, group: AgentGroup, sender_session_id: str, *, target: str | None = None,
    ) -> str:
        sender = self.repo.sessions.get(sender_session_id)
        sender_name = sender.name if sender else "用户"
        lines = [
            f"【群组 {group.name} · 用户消息】",
            f"群组目标：{group.objective or '（无）'}",
            f"发送者：{sender_name}（用户）",
            "",
        ]
        # 结构化意图：用户消息定向投给有结构化职责的成员时，把「本轮任务 +
        # 完成判据」放在用户消息之前，避免成员只把它当普通聊天转发。
        if target and group.handoff != "message":
            raw_intent = self.repo.groups.member_intents(group.id).get(target)
            ask = build_intent_ask(
                from_name=sender_name, from_session_id=sender_session_id,
                raw_intent=raw_intent, round_no=int(group.round_no or 0),
            )
            if ask:
                lines.append(render_intent_ask(ask).lstrip("\n"))
                lines.append("")
        return "\n".join(lines)

    # ---- 接力推进 --------------------------------------------------------
    async def _advance_group_relay(self, group: AgentGroup, turn: Any, output: str) -> None:
        """确定性轮转：A 轮次完成后把公开输出交给下一发言者。

        由 `RuntimeManager.on_turn_completed` 在协作属于群组时调用。
        """
        if not group.auto_relay or group.status != "active":
            return
        # 事件级同步：任务一旦有阶段投影，投递由 stage.unlocked/rework 反应规则驱动，
        # 旧轮转不能再派下一棒（避免与新链路双驱动）；无阶段计划的任务保持旧行为。
        if getattr(self, "_stage_plan_active_for_group", None) and self._stage_plan_active_for_group(group.id):
            return
        collab = self.repo.collaborations.get(group.collaboration_id) if group.collaboration_id else None
        if collab is None or collab.status != CollaborationStatus.RUNNING.value:
            return
        # The in-memory turn object still says "running"; the DB row is the
        # source of truth (the pipeline calls us only after a successful run,
        # but failed/cancelled turns must never relay either).
        row = self.repo.turns.get(turn.id)
        if row is None or row.status != TurnStatus.COMPLETED.value:
            return
        if turn.session_id not in self.repo.groups.member_session_ids(group.id):
            return
        member_role = next(
            (m.role for m in self.repo.groups.members(group.id) if m.session_id == turn.session_id),
            None,
        )
        if member_role in ("user", REVIEWER_A, REVIEWER_B):
            # 真人用户和纯 Chat 审核者会话轮次都不是普通 Relay 的一棒；
            # Reviewer 只由 Gate 调用器消费注入证据，不进入旧轮转派发。
            return

        # 任务模式保留正式验收；会话式接力不暴露 report_verdict，因此只会由
        # 用户停止 / max_rounds / 重试耗尽结束。
        if group.handoff == "task" and group.verdict == "accepted":
            self._finish_accepted(group)
            return
        if not output.strip():
            return
        # 插话点名的"额外一棒"是旁支：正常下一棒在同一时刻已经派出去了，
        # 这一棒只把输出写进时间线，绝不能再触发一次接力（否则同一个人跑两次、
        # 轮次被推两次）。
        if self._is_sidecar_mention(turn):
            self._append_sidecar_output(group, turn, output)
            return

        delivered = getattr(self, "_group_delivered_turns", None)
        if delivered is None:
            delivered = set()
            self._group_delivered_turns = delivered
        key = (group.id, turn.id)
        if key in delivered:
            # 同一完成事件重复触发不重复启动下一轮。
            return
        delivered.add(key)

        evidence = self._collect_round_evidence(group, turn, output, member_role)
        gate: dict[str, Any] | None = None
        if evidence is not None and self._has_manual_review_bindings(group.id):
            gate = await self._run_review_gate(group, evidence)
            if gate["status"] == GateStatus.BLOCKED.value:
                self.event_bus.emit(
                    "group", None, status="review_blocked", group_id=group.id,
                    reasons=list(gate["reasons"]), reports=gate["reports"],
                    errors=gate["errors"],
                )
                return
            if gate["status"] == GateStatus.REWORK.value:
                self.event_bus.emit(
                    "group", None, status="review_rework", group_id=group.id,
                    reasons=list(gate["reasons"]), findings=gate["findings"],
                    reports=gate["reports"],
                )
                # 第一道闭环：REWORK 直接把驳回意见送回当前 Worker，
                # 不继续按旧轮转派给审核者；双审会话不启动旧 Agent Harness。
                relay_body = self._build_rework_relay_body(group, evidence, gate)
                self._conversations.ensure_conversation(
                    "task", turn.session_id, title=f"群组对话 · {group.name}",
                )
                self._conversations.append(
                    "task:" + turn.session_id,
                    sender_id="gate", sender_type="relay", content=relay_body,
                    source_session_id=turn.session_id, source_turn_id=turn.id,
                    status="created", metadata={"group_rework": group.id, "round_id": gate["round_id"]},
                )
                self.ensure_worker(turn.session_id).enqueue_user(
                    relay_body, collaboration_id=group.collaboration_id,
                )
                return
            if gate["status"] == GateStatus.COMPLETE.value:
                group.verdict = "accepted"
                group.verdict_reason = "Reviewer A/B 均 PASS，确定性双审 Gate 完成"
                self.repo.groups.update(group)
                self.event_bus.emit(
                    "group", None, status="review_passed", group_id=group.id,
                    round_id=gate.get("round_id"), pass_count=gate.get("pass_count"),
                )
                self._finish_accepted(group)
                return

        manual_routes = self.repo.groups.routes(group.id)
        active_route = (
            self.repo.groups.route_for_source(group.id, turn.session_id)
            if manual_routes else None
        )
        target = (
            active_route["target_session_id"] if active_route is not None else None
        ) if manual_routes else self._next_speaker(group.id, turn.session_id)
        if target is None:
            if manual_routes:
                self._append_unrouted_output(group, turn, output)
                self.event_bus.emit(
                    "group", None, status="relay_waiting", group_id=group.id,
                    from_session_id=turn.session_id, reason="当前成员没有人工传递线路",
                )
                return
            self._finish_group(group, "single_speaker")
            return

        # 本轮成功完成：清掉失败计数，重试额度按"连续失败"计算。
        if int(group.retry_count or 0):
            group.retry_count = 0
            self.repo.groups.update(group)

        # @ 临时插入：被 @ 的成员只补一次发言，结束后回到原接力位置，
        # 不推进轮次、不把链路改道成"被 @ 者的下一棒"。
        resume_target = self._mention_resume_target(group, turn, current=turn.session_id)
        if resume_target is not None:
            target = resume_target
            active_route = None
            self.event_bus.emit(
                "group", None, status="mention_return", group_id=group.id,
                speaker_session_id=turn.session_id, resume_session_id=resume_target,
            )
        if group.handoff == "task" and group.verdict == "accepted":
            self._finish_accepted(group)
            return

        if group.max_rounds > 0 and int(group.round_no or 0) >= group.max_rounds:
            # max_rounds 的语义是"轮次"，delivery_count 是"每跳投递数"，
            # 用后者比会把 3 人组的两跳（≈0.67 轮）当成两轮直接掐断。
            self._finish_group(group, "max_rounds")
            return

        # G1：从末位回到首位 = 进入下一轮。轮次在派发前自增，标题里能立刻看到。
        if resume_target is None and self._is_new_round(group.id, turn.session_id, target):
            group.round_no = max(0, int(group.round_no or 0)) + 1
            group.retry_count = 0
            # 新一轮开始，上一轮的驳回结论保留到本轮结束，便于接力头引用。
            self.repo.groups.update(group)
            self._append_round_system_message(group, f"第 {group.round_no} 轮开始", kind="round")
            # 轮次完成 ≠ 任务完成：这里只报"一轮走完"，任务完成只由验收通过触发。
            self.event_bus.emit(
                "group.round_completed", None, group_id=group.id,
                round_no=int(group.round_no or 0) - 1,
                next_round=int(group.round_no or 0),
            )

        # Agent 的公开输出先进入群组共享时间线，再派给下一棒。
        # 空产出（模型无输出/失败轮）不进时间线——空气泡会让界面"闪一下就没了"。
        conversation_id = self._conversations.ensure_conversation(
            "group", group.id, title=group.name
        )
        self._backfill_if_needed(group, exclude_turn_id=turn.id)
        relay_message_id: str | None = None
        # 结构化意图：给下一棒的 ask（按目标成员意图生成）；message 模式保持
        # 自然对话语义，不注入任务式 ask。
        relay_ask = None
        if group.handoff != "message":
            relay_ask = self._relay_intent_ask(group, turn, target)
        if group.handoff != "message" and str(output or "").strip():
            message, _ = self._conversations.append(
                conversation_id,
                sender_id=turn.session_id,
                sender_type="agent",
                content=output,
                source_session_id=turn.session_id,
                source_turn_id=turn.id,
                target_session_id=target,
                status="created",
                metadata={"relay": True, **({"intent_ask": relay_ask} if relay_ask else {})},
            )
            relay_message_id = message.id
            self.event_bus.emit(
                "message.created", None, conversation_id=conversation_id,
                message_id=message.id, sequence=message.sequence, sender_type="agent",
                turn_id=turn.id,
            )
        # 空产出时没有时间线消息；投递簿录用合成 id（无时间线行）。
        relay_message_id = relay_message_id or new_id("msg")

        body = self._relay_context_header(group, turn, output, target=target)
        pending_text, pending_items = self._drain_interjections(group)
        if pending_text:
            body += "\n\n" + pending_text
        if active_route is not None:
            body = self._apply_route_text(body, active_route)

        # handoff=message：会话式传递——消息注入目标成员会话（聊天流），
        # 成员下一轮像"收到消息"一样自然回复（不强制任务工具轮）。
        # 发言者的输出同时进群组时间线（全员可见），再注入下一棒。
        if group.handoff == "message":
            group_conversation = self._conversations.ensure_conversation(
                "group", group.id, title=group.name,
            )
            self._backfill_if_needed(group, exclude_turn_id=turn.id)
            timeline_msg, _ = self._conversations.append(
                group_conversation,
                sender_id=turn.session_id,
                sender_type="agent",
                content=output,
                source_session_id=turn.session_id,
                source_turn_id=turn.id,
                target_session_id=target,
                status="created",
                metadata={"relay": True, "handoff": "message"},
            )
            self.event_bus.emit(
                "message.created", None, conversation_id=group_conversation,
                message_id=timeline_msg.id, sequence=timeline_msg.sequence,
                sender_type="agent", turn_id=turn.id,
            )
            self._conversations.ensure_conversation(
                "task", target, title=f"群组接力 · {group.name}",
            )
            self._conversations.append(
                "task:" + target,
                sender_id=turn.session_id,
                sender_type="relay",
                content=body,
                source_session_id=turn.session_id,
                source_turn_id=turn.id,
                status="created",
                metadata={"group_relay": group.id, "handoff": "message"},
            )
            self.ensure_worker(target).enqueue_user(
                body, collaboration_id=group.collaboration_id,
            )
            self.event_bus.emit(
                "group", None, status="relay_message", group_id=group.id,
                from_session_id=turn.session_id, to_session_id=target,
                message_id=timeline_msg.id,
            )
            self._mark_interjections_handled(pending_items)
            return

        delivery, reason = await self.bus.enqueue(
            collaboration_id=collab.id,
            sender_session_id=turn.session_id,
            recipient_session_id=target,
            body=body,
            source_turn_id=turn.id,
            causation_id=turn.id,
            task_id=turn.task_id,
            chain_depth=turn.chain_depth + 1,
            trace_id=turn.trace_id or turn.id,
            correlation_id=turn.correlation_id or turn.trace_id or turn.id,
            message_id=relay_message_id,
        )
        if delivery is None:
            self.event_bus.emit(
                "group", None, status="relay_skipped", group_id=group.id,
                reason=reason, target_session_id=target, message_id=relay_message_id,
            )
            if reason == "重复投递已忽略":
                # 幂等重复：这一棒已经派过，不能因此把群组收尾。
                return
            # A01：投递额度耗尽 / 协作已关闭 → 群组必须一起进终态，
            # 不能留下 group=active / collaboration=running / task=running。
            if reason == "达到最大投递轮数":
                self._append_round_system_message(
                    group, "已达到最大投递轮数，停止接力，请人工处理", kind="retry",
                )
                self._terminate_group(
                    group, "delivery_limit", status="stopped", task_status="failed",
                )
            else:
                self._terminate_group(
                    group, "collaboration_closed", status="stopped", task_status="failed",
                )
            return
        # 投递确实成功了，才把插话标记为已处理（失败时留在队列等下一次边界）。
        self._mark_interjections_handled(pending_items)
        # 插话里 @ 的成员：补一次临时发言，结束后仍回到 target（不改变接力位置）。
        for mentioned in self._interjection_mentions(pending_items, exclude=turn.session_id):
            if mentioned == target:
                # 下一棒本来就是他，不必重复投递（同一 source_turn 会被唯一键吞掉）。
                continue
            await self.bus.enqueue(
                collaboration_id=collab.id,
                sender_session_id="system",
                recipient_session_id=mentioned,
                body=(
                    f"【群组插话·点名】群组：{group.name}\n"
                    f"群组目标：{group.objective or '（无）'}\n"
                    f"用户在接力期间点名让你补充一次，说完即回到原接力顺序。\n\n"
                    + pending_text
                ),
                source_turn_id=turn.id,
                causation_id=f"mention-extra:{group.id}:{target}",
                task_id=turn.task_id,
                chain_depth=turn.chain_depth + 1,
                trace_id=turn.trace_id or turn.id,
                correlation_id=turn.correlation_id or turn.trace_id or turn.id,
                message_id=relay_message_id,
            )
            self.event_bus.emit(
                "group", None, status="mention", group_id=group.id,
                mentioned_session_id=mentioned, resume_session_id=target,
                message_id=relay_message_id,
            )
        self._conversations.attach_delivery(relay_message_id, delivery.id, target_session_id=target)
        self._conversations.update_status(relay_message_id, "delivered")
        self.event_bus.emit(
            "message.delivered", None, conversation_id=conversation_id,
            message_id=relay_message_id, sequence=0,
            delivery_id=delivery.id, target_session_id=target,
        )
        if collab.task_id:
            task = self.repo.tasks.get(collab.task_id)
            if task is not None:
                progress = dict(task.progress)
                progress["delivery_count"] = int(progress.get("delivery_count", 0)) + 1
                self.repo.tasks.update_progress(collab.task_id, progress)
        self.event_bus.emit(
            "group", None, status="relay", group_id=group.id,
            from_session_id=turn.session_id, to_session_id=target,
            turn_id=turn.id, delivery_id=delivery.id,
        )

    def _turn_causation(self, turn: Any) -> str:
        delivery_id = getattr(turn, "source_delivery_id", None)
        if not delivery_id:
            return ""
        delivery = self.repo.deliveries.get(delivery_id)
        return (delivery.causation_id or "") if delivery is not None else ""

    def _is_sidecar_mention(self, turn: Any) -> bool:
        return self._turn_causation(turn).startswith("mention-extra:")

    def _append_sidecar_output(self, group: AgentGroup, turn: Any, output: str) -> None:
        """插话点名那一棒的输出：只进时间线，不派下一棒、不推进轮次。"""
        conversation_id = self._conversations.ensure_conversation(
            "group", group.id, title=group.name
        )
        message, _ = self._conversations.append(
            conversation_id,
            sender_id=turn.session_id,
            sender_type="agent",
            content=output,
            source_session_id=turn.session_id,
            source_turn_id=turn.id,
            status="created",
            metadata={"mention_extra": True},
        )
        self.event_bus.emit(
            "message.created", None, conversation_id=conversation_id,
            message_id=message.id, sequence=message.sequence, sender_type="agent",
            turn_id=turn.id,
        )

    def _append_unrouted_output(self, group: AgentGroup, turn: Any, output: str) -> None:
        """人工单向线路的末端输出只进时间线，群组保持 active 等待用户编排。"""
        conversation_id = self._conversations.ensure_conversation(
            "group", group.id, title=group.name
        )
        message, _ = self._conversations.append(
            conversation_id,
            sender_id=turn.session_id,
            sender_type="agent",
            content=output,
            source_session_id=turn.session_id,
            source_turn_id=turn.id,
            status="created",
            metadata={"manual_route_terminal": True},
        )
        self.event_bus.emit(
            "message.created", None, conversation_id=conversation_id,
            message_id=message.id, sequence=message.sequence, sender_type="agent",
            turn_id=turn.id,
        )

    @staticmethod
    def _apply_route_text(body: str, route: dict[str, Any]) -> str:
        """把人工文字放在真正投递正文的最前/最后；不污染群组公开时间线。"""
        header = str(route.get("header_text") or "").strip()
        footer = str(route.get("footer_text") or "").strip()
        if header:
            body = f"{header}\n\n{body}"
        if footer:
            body = f"{body}\n\n{footer}"
        return body

    def _relay_intent_ask(self, group: AgentGroup, turn: Any, target: str) -> dict[str, Any] | None:
        """按目标成员的结构化意图生成本轮 ask；目标没有意图时返回 None。"""
        raw_intent = self.repo.groups.member_intents(group.id).get(target)
        if not render_member_intent(raw_intent):
            return None
        sender = self.repo.sessions.get(turn.session_id)
        sender_name = sender.name if sender else turn.session_id
        target_session = self.repo.sessions.get(target)
        target_name = target_session.name if target_session else target
        return build_intent_ask(
            from_name=sender_name, from_session_id=turn.session_id,
            raw_intent=raw_intent, round_no=int(group.round_no or 0),
            target_name=target_name,
        )

    def _relay_context_header(
        self, group: AgentGroup, turn: Any, output: str, *, target: str | None = None,
    ) -> str:
        sender = self.repo.sessions.get(turn.session_id)
        sender_name = sender.name if sender else turn.session_id
        round_no = int(group.round_no or 0)
        if group.handoff == "message":
            # G6：原始任务上下文与当前接力消息逻辑分离——原始指令只投给首位
            # 成员一次，后续成员只收上一位公开输出 + 任务上下文引用，
            # 不得把原始指令反复当新真人消息投递。
            return "\n".join([
                f"【群组对话接力】群组：{group.name}",
                f"当前轮次：第 {round_no} 轮" if round_no else "当前轮次：第 0 轮（首轮）",
                f"上一发言者：{sender_name}",
                "这是持续对话，不是验收任务。请直接围绕上一条消息的真实意图自然回应；",
                "除非消息明确要求工程操作，否则不要检查工作区、Git 或代码索引。",
                "【任务上下文】当前任务目标已持久化保存（见群组任务记录），按需引用即可；",
                "不要把用户原始指令再复述或当作你收到的消息——你收到的只有上一位的公开输出。",
                "",
                "上一条公开消息：",
                "",
            ]) + output
        lines = [
            f"【群组接力】群组：{group.name}",
            f"群组目标：{group.objective or '（无）'}",
            f"当前轮次：第 {round_no} 轮" if round_no else "当前轮次：第 0 轮（首轮）",
        ]
        if group.verdict == "rejected" and group.verdict_reason:
            lines.append(f"上一轮验收结论：驳回 —— {group.verdict_reason}")
        lines += [
            f"上一发言者：{sender_name}（轮次 {turn.id[:8]}）",
        ]
        # 结构化意图：目标成员的结构化职责 → 本轮 ask（为什么给我/要我做什么/
        # 做到什么算完/交接给谁），放在上一段公开输出之前。
        ask_text = ""
        if target:
            ask = self._relay_intent_ask(group, turn, target)
            if ask:
                ask_text = render_intent_ask(ask)
        if ask_text:
            lines.append(ask_text.lstrip("\n"))
        lines += [
            "",
            "以下是上一发言者的公开输出，请在此基础上继续执行、分析、审查或回复：",
            "",
        ]
        return "\n".join(lines) + output

    def _has_pending_group_delivery(self, group: AgentGroup) -> bool:
        """群组接力链上是否还有已入队、尚未开跑的投递（turn 边界空窗判定）。"""
        if not group.collaboration_id:
            return False
        for item in self.repo.deliveries.list_pending():
            if item.collaboration_id == group.collaboration_id:
                return True
        return False

    def _running_group_speaker(self, group: AgentGroup) -> str | None:
        """当前有轮次在跑的成员（用于判断插话是入队还是打断）。"""
        for session_id in self.repo.groups.member_session_ids(group.id):
            worker = self.workers.get(session_id)
            if worker is not None and worker.current_turn_id:
                return session_id
        return None

    def _mention_resume_target(
        self, group: AgentGroup, turn: Any, *, current: str,
    ) -> str | None:
        """@ 临时插入的轮次结束后要回到的"原接力位置"。

        约定：由 `send_group_message` 的 @ 派发写入
        ``causation_id = "mention:<group_id>:<resume_session_id>"``；
        该轮次完成时按原位置继续，而不是按"被 @ 者的下一棒"改道。
        """
        delivery_id = getattr(turn, "source_delivery_id", None)
        if not delivery_id:
            return None
        delivery = self.repo.deliveries.get(delivery_id)
        if delivery is None:
            return None
        causation = getattr(delivery, "causation_id", None) or ""
        if not causation.startswith("mention:"):
            return None
        parts = causation.split(":", 2)
        if len(parts) < 3 or parts[1] != group.id:
            return None
        resume = parts[2] or None
        if not resume or resume == current:
            return None
        if resume not in self.repo.groups.member_session_ids(group.id):
            # 原位置成员已被移除：退回正常轮转，避免把链派给不存在的人。
            return None
        return resume

    def _is_new_round(self, group_id: str, current_session_id: str, target: str) -> bool:
        """从末位回到首位才算新一轮；成员变动后按当前顺序判定。"""
        speakers = [m.session_id for m in self.repo.groups.members(group_id) if m.role != "user"]
        if len(speakers) < 2 or not speakers:
            return False
        return speakers[0] == target and speakers[-1] == current_session_id

    def _append_round_system_message(
        self, group: AgentGroup, text: str, *, kind: str,
        extra_metadata: dict[str, Any] | None = None,
    ):
        """轮次/验收结论/意图信号写进群组共享时间线（sender_type=system）。"""
        conversation_id = self._conversations.ensure_conversation(
            "group", group.id, title=group.name
        )
        metadata: dict[str, Any] = {"kind": kind, "round": int(group.round_no or 0)}
        if extra_metadata:
            metadata.update(extra_metadata)
        message, _ = self._conversations.append(
            conversation_id,
            sender_id="system",
            sender_type="system",
            content=text,
            status="completed",
            metadata=metadata,
        )
        self.event_bus.emit(
            "message.created", None, conversation_id=conversation_id,
            message_id=message.id, sequence=message.sequence, sender_type="system",
        )
        return message

    def _drain_interjections(self, group: AgentGroup) -> tuple[str, list]:
        """取出待处理插话：只组装文本，**不**标记 handled。

        标记必须在投递真正成功之后做（`_mark_interjections_handled`），否则
        协作风控拒绝入队时，用户补充的要求会被静默丢掉却显示"已处理"。
        """
        items = self.repo.groups.pending_interjections(group.id)
        if not items:
            return "", []
        lines = ["", "【用户在接力期间补充的要求（请在本次执行中一并满足）】"]
        for item in items:
            lines.append(f"- {item.content}")
        return "\n".join(lines), list(items)

    def _mark_interjections_handled(self, items: list) -> None:
        for item in items:
            self.repo.groups.mark_interjection_handled(item.id)

    def _interjection_mentions(self, items: list, *, exclude: str | None) -> list[str]:
        """插话里被 @ 的成员（入队时存进 mention_session_ids，这里必须消费）。"""
        seen: list[str] = []
        for item in items:
            for session_id in getattr(item, "mention_session_ids", ()) or ():
                if session_id and session_id != exclude and session_id not in seen:
                    seen.append(session_id)
        return seen

    def record_done_criteria_report(
        self,
        group_id: str,
        session_id: str,
        turn_id: str | None,
        *,
        satisfied: bool,
        evidence: str = "",
    ) -> dict[str, Any]:
        """D-1：成员自报完成判据与证据；未达成时合流 D-2 暂停等待人工。"""
        group = self.repo.groups.get(group_id)
        if group is None:
            return {"status": "error", "error": "群组不存在"}
        if group.handoff == "message":
            return {"status": "denied", "error": "会话式接力不启用完成判据自报"}
        if group.status != "active":
            return {"status": "denied", "error": f"群组状态为 {group.status}，不能提交完成判据"}
        if session_id not in set(self.repo.groups.member_session_ids(group_id)):
            return {"status": "denied", "error": "当前会话不是该群组成员"}
        clean_evidence = (evidence or "").strip()[:4000]
        report = self.repo.groups.add_done_criteria_report(
            group_id=group_id, session_id=session_id, turn_id=turn_id,
            satisfied=bool(satisfied), evidence=clean_evidence,
            round_no=int(group.round_no or 0),
        )
        member = self.repo.sessions.get(session_id)
        member_name = member.name if member else session_id
        status_text = "已达成" if satisfied else "未达成"
        self._append_round_system_message(
            group,
            f"成员 {member_name} 自报完成判据{status_text}" + (
                f"：{clean_evidence}" if clean_evidence else ""
            ),
            kind="done_criteria",
            extra_metadata={
                "report_id": report["id"], "session_id": session_id,
                "satisfied": bool(satisfied), "evidence": clean_evidence,
                "round_no": report["round_no"],
            },
        )
        self.event_bus.emit(
            "group", None, status="done_criteria_reported", group_id=group_id,
            member_session_id=session_id, report_id=report["id"],
            satisfied=bool(satisfied), evidence=clean_evidence,
            round_no=report["round_no"], turn_id=turn_id,
        )
        result: dict[str, Any] = {
            "status": "ok", "report": report, "satisfied": bool(satisfied),
            "round_no": report["round_no"], "paused": False,
        }
        if not satisfied:
            signal_result = self.record_intent_signal(
                group_id, session_id, turn_id, "blocked",
                reason=f"完成判据未达成：{clean_evidence or '成员自报未满足'}",
                details={
                    "source": "done_criteria_report",
                    "report_id": report["id"],
                    "satisfied": False,
                },
            )
            result["signal"] = signal_result
            result["paused"] = bool(signal_result.get("paused"))
        return result

    def _aggregate_done_criteria(
        self, group: AgentGroup, speakers: list[str],
    ) -> dict[str, Any]:
        """D-1 聚合验收：仅「本轮有任意自报」时启用，避免旧流程被强制判失败。

        - 本轮（group.round_no）没有任何自报：返回 ``verdict_only``，保持旧
          ``report_verdict`` 语义兼容；
        - 本轮一旦有成员自报：``required_sessions`` 是全部非 user 发言成员，
          未自报或自报未达成都会令 ``passed=False``。这份自报要求由运行时对
          所有 task 群组成员统一注入（见 agent_builder），与成员 intent 是
          legacy 字符串还是结构化对象无关；legacy 成员同样可以（也必须）
          调用 report_done_criteria 自报证据。
        """
        reports = self.repo.groups.latest_done_criteria_reports(
            group.id, round_no=int(group.round_no or 0),
        )
        if not reports:
            return {
                "mode": "verdict_only",
                "required_sessions": speakers,
                "reported": [],
                "missing": [],
                "unsatisfied": [],
                "passed": None,
            }
        report_map = {str(item["session_id"]): item for item in reports}
        missing = [sid for sid in speakers if sid not in report_map]
        unsatisfied = [
            sid for sid in speakers
            if sid in report_map and not bool(report_map[sid]["satisfied"])
        ]
        return {
            "mode": "criteria_aggregate",
            "required_sessions": speakers,
            "reported": [
                {
                    "session_id": sid,
                    "satisfied": bool(item["satisfied"]),
                    "evidence": item.get("evidence", ""),
                    "round_no": item.get("round_no", 0),
                }
                for sid, item in report_map.items()
            ],
            "missing": missing,
            "unsatisfied": unsatisfied,
            "passed": not missing and not unsatisfied,
        }

    def record_group_verdict(
        self, group_id: str, session_id: str, accepted: bool, reason: str = "",
    ) -> dict[str, Any]:
        """G2：末位成员提交验收结论。只有发言顺序最后一位可以写。

        D-1：若本轮已有成员 done_criteria 自报，则做聚合验收——全部发言成员
        都已自报且均 satisfied 才能 accepted，否则强制 rejected 并写明缺口；
        本轮没有任何自报时保持 verdict_only 兼容。
        """
        group = self.repo.groups.get(group_id)
        if group is None:
            return {"status": "error", "error": "群组不存在"}
        if group.handoff == "message":
            return {
                "status": "denied",
                "error": "会话式接力不启用成员验收；请由用户停止或设置最大轮次",
            }
        if group.status != "active":
            return {"status": "denied", "error": f"群组状态为 {group.status}，不能提交验收"}
        speakers = [m.session_id for m in self.repo.groups.members(group_id) if m.role != "user"]
        if not speakers:
            return {"status": "denied", "error": "群组没有发言成员"}
        if session_id != speakers[-1]:
            return {
                "status": "denied",
                "error": "只有发言顺序最后一位成员可以提交最终验收",
                "expected_session_id": speakers[-1],
            }
        if group.handoff == "task" and group.verdict == "accepted":
            return {"status": "duplicate", "verdict": "accepted"}

        aggregate = self._aggregate_done_criteria(group, speakers)
        clean_reason = (reason or "").strip()[:500]
        effective_accepted = bool(accepted)
        if aggregate["mode"] == "criteria_aggregate" and not aggregate["passed"]:
            effective_accepted = False
            parts: list[str] = []
            if aggregate["missing"]:
                parts.append("未自报成员：" + "、".join(aggregate["missing"]))
            if aggregate["unsatisfied"]:
                parts.append("未达成成员：" + "、".join(aggregate["unsatisfied"]))
            prefix = "完成判据聚合未通过（" + "；".join(parts) + "）"
            clean_reason = (f"{prefix}；{clean_reason}" if clean_reason else prefix)[:500]

        group.verdict = "accepted" if effective_accepted else "rejected"
        group.verdict_reason = clean_reason or None
        self.repo.groups.update(group)
        self.event_bus.emit(
            "group", None, status="verdict", group_id=group.id,
            accepted=bool(effective_accepted), requested_accepted=bool(accepted),
            reason=group.verdict_reason,
            round_no=int(group.round_no or 0), speaker_session_id=session_id,
            aggregate=aggregate,
        )
        return {
            "status": "ok",
            "verdict": group.verdict,
            "reason": group.verdict_reason,
            "round_no": int(group.round_no or 0),
            "will_end": bool(effective_accepted and group.handoff == "task"),
            "aggregate": aggregate,
        }

    def record_group_file_write(
        self,
        group_id: str,
        session_id: str,
        turn_id: str | None,
        *,
        tool: str,
        path: str,
    ) -> dict[str, Any]:
        """D-3：记录共享工作区写入；同一轮次跨成员写同一相对路径时告警。"""
        group = self.repo.groups.get(group_id)
        if group is None:
            return {"conflict": False}
        round_no = int(group.round_no or 0)
        conflicts = self.repo.groups.conflicting_group_file_writes(
            group_id, path=path, round_no=round_no, exclude_session_id=session_id,
        )
        self.repo.groups.add_group_file_write(
            group_id=group_id, session_id=session_id, turn_id=turn_id,
            tool=tool, path=path, round_no=round_no,
        )
        if not conflicts:
            return {"conflict": False, "path": path, "round_no": round_no}
        payload = {
            "status": "conflict",
            "path": path,
            "round_no": round_no,
            "conflicting_sessions": [c["session_id"] for c in conflicts],
            "conflicts": conflicts,
            "message": (
                f"共享工作区写入冲突：{path} 在本轮已由其他成员写入 "
                f"({', '.join(c['session_id'] for c in conflicts)})"
            ),
        }
        self._append_round_system_message(
            group, payload["message"], kind="conflict",
            extra_metadata=payload,
        )
        self.event_bus.emit(
            "group", None, status="shared_state_conflict",
            group_id=group_id, member_session_id=session_id,
            path=path, round_no=round_no,
            conflicting_sessions=payload["conflicting_sessions"], turn_id=turn_id,
        )
        return {"conflict": True, **payload}

    async def on_group_turn_failed(self, turn: Any, exc: BaseException) -> str | None:
        """G5：接力中的一轮失败 → 原地重试同一发言者；额度用完才终止整组。

        返回处理结果字符串（``retried`` / ``stopped`` / ``skipped:<why>``），
        便于事件日志与测试断言；任何情况下都不把失败轮次当成"完成"往下传。
        """
        group = self._group_for_collaboration(getattr(turn, "collaboration_id", None))
        if group is None:
            return "skipped:no_group"
        if not group.auto_relay or group.status != "active":
            return "skipped:inactive"
        if is_cancellation(exc):
            # 用户停止/暂停导致的取消不是异常，重试它等于违背用户意图。
            return "skipped:cancelled"
        row = self.repo.turns.get(turn.id)
        if row is None or row.status not in (
            TurnStatus.FAILED.value, TurnStatus.INTERRUPTED.value,
        ):
            return "skipped:not_failed"
        members = self.repo.groups.member_session_ids(group.id)
        if turn.session_id not in members:
            return "skipped:not_member"
        collab = self.repo.collaborations.get(group.collaboration_id) if group.collaboration_id else None
        if collab is None or collab.status != CollaborationStatus.RUNNING.value:
            return "skipped:collab_closed"
        if group.handoff == "task" and group.verdict == "accepted":
            # 末位成员先提交了"验收通过"、随后这一轮才报错：验收结论优先，
            # 补一次收尾即可，不要让失败重试把已验收的群组再拉起来。
            self._finish_accepted(group)
            return "stopped:accepted"

        # A07：retry_limit=0 表示"不允许整棒重试"（首次失败即结束）；
        # 未设置（None）时用 DEFAULT_BATON_RETRY_LIMIT。
        raw_limit = getattr(group, "retry_limit", None)
        limit = DEFAULT_BATON_RETRY_LIMIT if raw_limit is None else max(0, int(raw_limit or 0))
        used = max(0, int(group.retry_count or 0))
        sender = self.repo.sessions.get(turn.session_id)
        speaker = sender.name if sender else turn.session_id
        decision = baton_retry_decision(used=used, limit=limit, cancelled=False)
        if decision.startswith("stop:"):
            self._append_round_system_message(
                group,
                f"{speaker} 连续失败 {used} 次（上限 {limit}），停止接力，请人工处理",
                kind="retry",
            )
            self._terminate_group(
                group, "retry_exhausted", status="stopped", task_status="failed",
            )
            return "stopped"

        group.retry_count = used + 1
        self.repo.groups.update(group)
        message = self._append_round_system_message(
            group,
            f"{speaker} 本轮执行失败，第 {group.retry_count}/{limit} 次重试",
            kind="retry",
        )
        # A02：重试正文必须携带失败轮次的原始输入（原文 / 任务修订 / 来源投递 /
        # 失败 turn / 最近有效交接），与恢复共用同一构造器。
        # G5：重试前过不确定副作用人工核验闸门——存在未核验外部副作用时
        # 禁止自动重试（避免危险重放），转人工核验。
        blocked = self._recovery_blocked_reason(group, collab)
        if blocked:
            self.event_bus.emit(
                "group", None, status="retry_blocked", group_id=group.id,
                reason=blocked, target_session_id=turn.session_id,
            )
            return f"blocked:{blocked}"
        body = self._retry_contexts.build(group, row, exc, attempt=group.retry_count).render()
        # 指数退避：给上游限流/瞬时故障留恢复窗口，避免失败即重试的死循环。
        delay = min(
            RETRY_BACKOFF_MAX_S,
            RETRY_BACKOFF_BASE_S * (2 ** max(0, group.retry_count - 1)),
        )
        if delay > 0:
            self.event_bus.emit(
                "group", None, status="retry_backoff", group_id=group.id,
                speaker_session_id=turn.session_id, attempt=group.retry_count,
                delay_s=delay,
            )
            await asyncio.sleep(delay)
            # 退避期间用户可能已经停止/暂停：不再投递。
            fresh = self.repo.groups.get(group.id)
            if fresh is None or not fresh.auto_relay or fresh.status != "active":
                return "skipped:interrupted_backoff"
            collab = self.repo.collaborations.get(fresh.collaboration_id or "")
            if collab is None or collab.status != CollaborationStatus.RUNNING.value:
                return "skipped:interrupted_backoff"
        delivery, reason = await self.bus.enqueue(
            collaboration_id=collab.id,
            sender_session_id="system",
            recipient_session_id=turn.session_id,
            body=body,
            source_turn_id=turn.id,
            causation_id=f"retry:{turn.id}:{group.retry_count}",
            task_id=turn.task_id,
            chain_depth=turn.chain_depth + 1,
            trace_id=turn.trace_id or turn.id,
            correlation_id=turn.correlation_id or turn.trace_id or turn.id,
            message_id=message.id,
        )
        if delivery is None:
            self.event_bus.emit(
                "group", None, status="retry_skipped", group_id=group.id,
                reason=reason, target_session_id=turn.session_id,
            )
            return f"skipped:{reason}"
        self.event_bus.emit(
            "group", None, status="retry", group_id=group.id,
            speaker_session_id=turn.session_id, attempt=group.retry_count,
            limit=limit, delivery_id=delivery.id,
        )
        return "retried"

    def _recovery_blocked_reason(self, group, collab) -> str | None:
        """A05：恢复前的人工核验闸门。

        有待核验的不确定外部副作用、或任务已被标记需要人工恢复时，
        不得新建一棒——否则会在旧操作未核验时又派新工作，绕开人工核验意图。
        返回阻塞原因（可展示）；返回 ``None`` 表示可以安全继续。
        """
        task = self.repo.tasks.get(group.task_id) if group.task_id else None
        if task is not None and (task.progress or {}).get("recovery_required"):
            return "task_recovery_required"
        uncertain_effects = 0
        try:
            uncertain_effects = int(
                self.repo.external_effects.count_uncertain(
                    self.repo.groups.member_session_ids(group.id)
                ) or 0
            )
        except Exception:  # noqa: BLE001 - 统计失败不阻断恢复
            uncertain_effects = 0
        if uncertain_effects:
            return "uncertain_external_effect"
        return None

    async def recover_active_groups(self) -> list[str]:
        """启动恢复：active 群组若没有在跑的轮次也没有 pending 投递，重新接上一棒。"""
        recovered: list[str] = []
        for group in self.repo.groups.list(status="active"):
            if not group.auto_relay or not group.collaboration_id:
                continue
            if getattr(self, "_stage_plan_active_for_group", None) and self._stage_plan_active_for_group(group.id):
                continue
            collab = self.repo.collaborations.get(group.collaboration_id)
            if collab is None or collab.status != CollaborationStatus.RUNNING.value:
                continue
            # A05：有待核验项时进入明确等待状态，不新增执行。
            blocked = self._recovery_blocked_reason(group, collab)
            if blocked is not None:
                self.event_bus.emit(
                    "group", None, status="recover_waiting_manual", group_id=group.id,
                    reason=blocked,
                )
                continue
            members = [m.session_id for m in self.repo.groups.members(group.id) if m.role != "user"]
            if not members:
                continue
            if any(
                self.workers.get(sid) is not None and self.workers[sid].current_turn_id
                for sid in members
            ):
                continue
            if any(self.repo.deliveries.pending_count(sid) for sid in members):
                # 已有 queued/claimed 的投递：把它们唤醒即可，绝不另投一棒。
                for sid in members:
                    if self.repo.deliveries.pending_count(sid):
                        self.ensure_worker(sid).wake_delivery()
                continue
            # 恢复要接在"最后一棒之后"，否则崩溃在 A→B 之间会把 A 重跑一遍。
            last_speaker = self._last_completed_speaker(collab.id)
            target = self._next_speaker(group.id, last_speaker)
            if target is None:
                continue
            causation = f"recover:{group.id}:{int(group.round_no or 0)}:{target}"
            if self._delivery_exists(collab.id, causation):
                continue
            # A02：恢复正文与重试共用同一构造器，携带原始输入与最近交接。
            anchor = self.repo.turns.last_completed(collab.id) if hasattr(self.repo.turns, "last_completed") else None
            context = self._retry_contexts.build(
                group, anchor, None, kind="recover",
            )
            context.continue_instruction = (
                "上一次执行被进程中断，系统已恢复编排。请从你的职责继续执行；"
                "如果你不是末位成员，完成后照常交接。"
            )
            body = context.render() + "\n"
            delivery, reason = await self.bus.enqueue(
                collaboration_id=collab.id,
                sender_session_id="system",
                recipient_session_id=target,
                body=body,
                source_turn_id=None,
                causation_id=causation,
                task_id=group.task_id,
                chain_depth=0,
                trace_id=f"group:{group.id}:recover",
                correlation_id=f"group:{group.id}",
            )
            if delivery is None:
                self.event_bus.emit(
                    "group", None, status="recover_skipped", group_id=group.id, reason=reason,
                )
                continue
            recovered.append(group.id)
            self.event_bus.emit(
                "group", None, status="recovered", group_id=group.id,
                target_session_id=target, delivery_id=delivery.id,
            )
        return recovered

    def _last_completed_speaker(self, collaboration_id: str) -> str | None:
        """协作里最后一棒成功完成的发言者（用于崩溃恢复定位下一棒）。"""
        return self.repo.turns.last_completed_speaker(collaboration_id)

    def _delivery_exists(self, collaboration_id: str, causation_id: str) -> bool:
        """恢复去重：同一 causation 的投递已存在就不再投（重启幂等）。"""
        return self.repo.deliveries.exists_causation(collaboration_id, causation_id)

    def _next_speaker(self, group_id: str, current_session_id: str | None) -> str | None:
        """确定性轮转：当前 Worker 的下一个可执行成员；审核席不进入旧 Relay。"""
        excluded_roles = {"user", REVIEWER_A, REVIEWER_B}
        members = [
            m for m in self.repo.groups.members(group_id)
            if m.role not in excluded_roles
        ]
        if not members:
            return None
        speakers = [m.session_id for m in members]
        if current_session_id in speakers:
            index = speakers.index(current_session_id)
            nxt = speakers[(index + 1) % len(speakers)]
            if nxt == current_session_id:
                return None
            return nxt
        # 当前发言者不在列表（用户消息触发）：交给第一个发言者。
        return speakers[0]

    # ---- 控制 ------------------------------------------------------------

    def _terminate_group(
        self,
        group: AgentGroup,
        reason: str,
        *,
        status: str,
        task_status: str | None = None,
        cancel_deliveries: bool = True,
        task_completed: bool = False,
    ) -> str:
        """群组终态的唯一收尾入口（A01）。

        群组、载体协作、关联 Task、待执行投递在仓储的同一事务里改写；
        事务提交后才做内存态收尾（关 signal、停当前轮次、发事件）。
        返回 ``ok`` / ``already_terminal`` / ``missing``。

        幂等：终态群组重复调用只返回 ``already_terminal``，不二次写库、
        不重复 emit；完成与停止并发时先落库者定终态，终态不回退。
        """
        result = self.repo.groups.terminate(
            group.id,
            status=status,
            reason=reason,
            collaboration_status=CollaborationStatus.ENDED.value,
            task_status=task_status or GROUP_TASK_STATUS_BY_REASON.get(reason, "cancelled"),
            cancel_deliveries=cancel_deliveries,
        )
        if result is None:
            return "missing"
        if not result["changed"]:
            return "already_terminal"
        collaboration_id = result["collaboration_id"]
        if collaboration_id:
            # signals.close 收的是 collaboration_id（不是 group.id）。
            self.signals.close(collaboration_id)
        self._stop_group_workers(collaboration_id, members=result["members"])
        # A08：终态事件已在同事务写入 event_outbox，这里提交后统一分发。
        if self._drain_outbox() == 0:
            self.event_bus.emit("group", None, status=status, group_id=group.id, reason=reason)
        if task_completed:
            self.event_bus.emit(
                "group.task_completed", None, group_id=group.id,
                verdict="accepted", round_no=int(group.round_no or 0),
            )
        return "ok"

    def _drain_outbox(self) -> int:
        """提交后分发事务事件箱；没有运行时排水口时退回直接 emit。"""
        drain = getattr(self, "drain_outbox", None)
        if drain is None:
            return 0
        try:
            return int(drain() or 0)
        except Exception as exc:  # noqa: BLE001 - 分发失败不能回滚已提交的终态
            self.event_bus.emit(
                "error", None, message=f"事件箱分发失败：{type(exc).__name__}",
            )
            return 0

    def _stop_group_workers(self, collaboration_id: str | None, *, members=()) -> None:
        """终态收尾：取消仍属于该协作的当前轮次（不新建执行）。"""
        if not collaboration_id:
            return
        for session_id in members:
            worker = self.workers.get(session_id)
            if worker is None or not worker.current_turn_id:
                continue
            turn = self.repo.turns.get(worker.current_turn_id)
            if turn is not None and turn.collaboration_id == collaboration_id:
                worker.stop_current()

    def _finish_accepted(self, group: AgentGroup) -> None:
        """验收通过的统一收尾（正常完成 / 空输出 / 失败后补偿三条路径共用）。

        幂等：群组已是终态时不再写第二轮结论消息，避免完成事件重复触发
        在时间线里留下重复的"验收通过"分隔条。
        """
        fresh = self.repo.groups.get(group.id)
        if fresh is not None and fresh.status != "active":
            return
        self._append_round_system_message(
            group, f"验收通过：{group.verdict_reason or '末位成员判定任务完成'}", kind="verdict"
        )
        # 终态必须彻底：只关 signal 不够，协作与任务会一直显示 running，
        # 已入队的投递也还在跑（宣称"accepted 即停止派活"在这一层不成立）。
        # 验收通过是正常完成：Task 写 completed，不能复用"用户停止"的 cancelled。
        self._terminate_group(
            group, "accepted", status="ended",
            task_status="completed", task_completed=True,
        )

    def _finish_group(self, group: AgentGroup, reason: str, *, status: str = "ended") -> None:
        """统一收尾（三条结束路径共用）：写 status + ended_reason、关协作
        signal、emit 一次。只有这一处写终态，避免单发言者/达上限/用户停止
        三处各写一遍、漏改 status（契约 §5.2.1 的终态条款）。

        跨表一致性（协作 / Task / 投递）由 :meth:`_terminate_group` 在同一事务内完成。
        """
        self._terminate_group(group, reason, status=status)

    async def start_group(self, group_id: str) -> dict[str, Any]:
        group = self.repo.groups.get(group_id)
        if group is None:
            return {"status": "error", "error": "群组不存在"}
        if group.status == "archived":
            return {"status": "denied", "error": "群组已归档"}
        if group.status in ("ended", "stopped"):
            return {"status": "denied", "error": "群组已结束，无法重新开始"}
        collab = self.repo.collaborations.get(group.collaboration_id) if group.collaboration_id else None
        if collab is None:
            return {"status": "error", "error": "群组载体协作不存在"}
        if collab.status == CollaborationStatus.PAUSED.value:
            had_open_signal = (
                self.repo.groups.open_intent_signal(group_id, scope="group") is not None
            )
            await self.resume_collaboration(collab.id)
        else:
            had_open_signal = False
        if group.status == "paused":
            # 开始 = 恢复：群组状态回到 active，与 resume_group 语义一致。
            group.status = "active"
            self.repo.groups.update(group)
        # 结构化意图：恢复即视为人工已处理 open 的 blocked/need_info 信号。
        self._resolve_open_intent_signals(group_id, by="user")
        self.event_bus.emit("group", None, status="started", group_id=group_id)
        if had_open_signal:
            await self._continue_group_after_resume(group)
        return {"status": "ok", "collaboration_status": self.repo.collaborations.get(collab.id).status}

    def pause_group(self, group_id: str) -> None:
        """暂停自动接力：当前轮次跑完后不再启动下一轮（≠ 取消当前执行）。"""
        group = self.repo.groups.get(group_id)
        if group is None:
            raise KeyError("群组不存在")
        if group.status in ("ended", "stopped", "archived"):
            # 终态守卫：否则 pause 后 resume 会把已结束的群组复活。
            raise ValueError(f"群组状态为 {group.status}，不能暂停")
        group.auto_relay = False
        group.status = "paused"
        self.repo.groups.update(group)
        if group.collaboration_id:
            self.pause_collaboration(group.collaboration_id)
        self.event_bus.emit("group", None, status="paused", group_id=group_id)

    async def resume_group(self, group_id: str) -> None:
        group = self.repo.groups.get(group_id)
        if group is None:
            raise KeyError("群组不存在")
        if group.status in ("ended", "stopped", "archived"):
            raise ValueError(f"群组状态为 {group.status}，不能恢复")
        had_open_signal = (
            self.repo.groups.open_intent_signal(group_id, scope="group") is not None
        )
        if group.collaboration_id:
            await self.resume_collaboration(group.collaboration_id)
        group.auto_relay = True
        group.status = "active"
        self.repo.groups.update(group)
        # 结构化意图：人工 resume 视为已处理 open 的 blocked/need_info 信号。
        self._resolve_open_intent_signals(group_id, by="user")
        self.event_bus.emit("group", None, status="resumed", group_id=group_id)
        if had_open_signal:
            await self._continue_group_after_resume(group)

    async def _continue_group_after_resume(self, group: AgentGroup) -> None:
        """D-2：意图信号暂停后人工 resume 的续跑。

        暂停期间完成的最后一棒不会自动派下一棒；resume 时若存在 open 意图信号
        且没有在途投递/运行中轮次，则接在最后一棒之后续派。已有投递或已派过的
        轮次绝不重复派发（幂等）。
        """
        collab_id = group.collaboration_id
        if not collab_id:
            return
        collab = self.repo.collaborations.get(collab_id)
        if collab is None or collab.status != CollaborationStatus.RUNNING.value:
            return
        members = [
            m.session_id for m in self.repo.groups.members(group.id) if m.role != "user"
        ]
        if any(self.repo.deliveries.pending_count(sid) for sid in members):
            return
        if any(
            self.workers.get(sid) is not None and self.workers[sid].current_turn_id
            for sid in members
        ):
            return
        turn = self.repo.turns.last_completed(collab_id)
        if turn is None:
            return
        if self._delivery_exists(collab_id, turn.id):
            return
        delivered = getattr(self, "_group_delivered_turns", None) or set()
        if (group.id, turn.id) in delivered:
            return
        output = ""
        for message in reversed(self.repo.messages.list(turn.session_id, limit=200)):
            if message.turn_id == turn.id and message.role == "assistant":
                output = message.content or ""
                break
        if not output.strip():
            return
        await self._advance_group_relay(group, turn, output)

    def stop_group(self, group_id: str, reason: str = "用户停止群组") -> None:
        group = self.repo.groups.get(group_id)
        if group is None:
            raise KeyError("群组不存在")
        # 用户停止：群组 stopped / 协作 ended / Task cancelled / 投递取消，
        # 四张表在同一事务里落库（A01）。
        self._terminate_group(
            group, reason, status="stopped", task_status="cancelled",
        )
