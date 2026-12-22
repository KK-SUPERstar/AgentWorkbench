"""执行管线（ExecutionPipeline）。

R2.5 目的：把 ``SessionWorker`` 里「adapter 装配 → 模型调用 → 工具循环 → 事件桥接」
搬到独立类，让 worker 只负责队列与轮次编排。

严格约束：

* **不写 Turn / Session 状态**：需要改状态时调用 ``TurnLifecycle``；
* 只搬运原有语句与顺序，不新增重试、不改事件字段、不改错误文本；
* 工具回调在本阶段仍由 worker 持有（Step 1），管线通过 ``host`` 调用，
  下一阶段再迁入本类。
"""

from __future__ import annotations

import dataclasses
import inspect
import json
from pathlib import Path
from typing import Any

from agent_workbench.adapters.base import AdapterEvent
from agent_workbench.adapters.registry import create_adapter
from agent_workbench.config import (
    DEFAULT_COMMAND_TIMEOUT,
    DEFAULT_MAX_TOOL_OUTPUT_CHARS,
    DEFAULT_MAX_TOOL_RESULT_STORE_CHARS,
    attachments_dir,
)
from agent_workbench.domain.entities import Session, Turn
from agent_workbench.domain.enums import MessageKind, MessageRole, SessionStatus
from agent_workbench.providers.specs import resolve_member_thinking
from agent_workbench.runtime.context_budget import trim_injected_context
from agent_workbench.runtime.context_engine import record_group_intent_audit
from agent_workbench.runtime.guard import ExecutionGuard, GuardConfig
from agent_workbench.runtime.intent import audit_injection, normalize_intent, render_member_intent
from agent_workbench.runtime.turn_errors import GuardBlockedError
from agent_workbench.runtime.turn_lifecycle import TurnLifecycle
from agent_workbench.tools.context import ActiveCollaboration, SessionDeps
from agent_workbench.tools.truncation import cap_tool_output
from agent_workbench.utils.ids import new_id
from agent_workbench.utils.redact import redact


class ExecutionPipeline:
    """Adapter assembly and the model/tool loop for one turn."""

    def __init__(self, host: Any, lifecycle: TurnLifecycle):
        self.host = host
        self.lifecycle = lifecycle

    # ---- host shims（只读访问 worker 的既有属性） -------------------------
    @property
    def repo(self):
        return self.host.repo

    @property
    def event_bus(self):
        return self.host.event_bus

    @property
    def bus(self):
        return self.host.bus

    @property
    def session_id(self) -> str:
        return self.host.session_id

    @property
    def manager(self):
        return self.host.manager

    @property
    def memory(self):
        return self.host.memory

    @property
    def conversations(self):
        return self.host.conversations

    @property
    def semaphore(self):
        return self.host.semaphore

    @property
    def memory_context_provider(self):
        return self.host.memory_context_provider

    @property
    def memory_authorized_provider(self):
        return self.host.memory_authorized_provider

    @property
    def memory_record_provider(self):
        return self.host.memory_record_provider

    @property
    def usage_record_provider(self):
        return self.host.usage_record_provider

    # ---- guard -----------------------------------------------------------
    def build_guard(self, turn: Turn) -> ExecutionGuard:
        settings: dict[str, Any] = {}
        if self.host.guard_settings_provider is not None:
            try:
                settings = dict(self.host.guard_settings_provider() or {})
            except Exception:  # noqa: BLE001
                settings = {}
        return ExecutionGuard(
            self.repo.db,
            config=GuardConfig.from_settings(settings),
            session_id=self.session_id,
            turn_id=turn.id,
        )

    def read_side_effect_state(self):
        from agent_workbench.providers.retry import SideEffectState

        state = SideEffectState()
        manager = self.host._side_effects
        if manager is not None:
            state.has_uncertain = manager.pending_count() > 0
        return state

    # ---- collaboration ---------------------------------------------------
    def build_collaboration(self, collaboration_id: str | None, turn_id: str) -> ActiveCollaboration | None:
        from agent_workbench.domain.enums import CollaborationMode

        if not collaboration_id:
            return None
        collab = self.repo.collaborations.get(collaboration_id)
        if collab is None or collab.status != "running":
            return None
        if collab.mode != CollaborationMode.ACTIVE.value:
            # Relay mode forwards full outputs in RuntimeManager; exposing
            # send_message here would double-send and let the model bypass the
            # configured graph.
            return None
        members = self.repo.collaborations.members(collab.id)
        targets = self.repo.collab_edges.targets(collab.id, self.session_id)
        if not targets and members:
            targets = [mid for mid in members if mid != self.session_id][:1]
        allowed = {self.session_id: "self"}
        for target_id in targets:
            peer = self.repo.sessions.get(target_id)
            allowed[target_id] = peer.name if peer else target_id
        primary = targets[0] if targets else (members[0] if members else collab.partner_session_id)
        if primary == self.session_id and len(members) > 1:
            primary = next((mid for mid in members if mid != self.session_id), primary)
        peer = self.repo.sessions.get(primary)
        return ActiveCollaboration(
            collaboration_id=collab.id,
            mode=collab.mode,
            self_session_id=self.session_id,
            peer_session_id=primary,
            peer_name=peer.name if peer else primary,
            allowed_targets=allowed,
            send=lambda target, content: self.manager.send_from_collaboration(
                collab.id, self.session_id, target, content, turn_id
            ),
            finish=lambda reason: self.manager.finish_collaboration(collab.id, reason),
        )

    def build_group_context(self, collaboration_id: str | None) -> tuple[Any | None, bool]:
        """按协作反查群组并判定当前会话是否末位发言者。"""
        if not collaboration_id:
            return None, False
        group = self.manager._group_for_collaboration(collaboration_id)
        if group is None:
            return None, False
        speakers = [
            member.session_id for member in self.repo.groups.members(group.id)
            if member.role != "user"
        ]
        return group, bool(speakers) and speakers[-1] == self.session_id

    async def notify_manager_completed(self, turn: Turn, output: str, result) -> None:
        try:
            await self.manager.on_turn_completed(self.host, turn, output, result)
        except Exception as exc:  # noqa: BLE001
            self.event_bus.emit("error", self.session_id, message=f"协作调度失败：{redact(str(exc))}")

    # ---- read advice -----------------------------------------------------
    def on_read_advice(self, advice: dict) -> None:
        """Surface a duplicate/stale read hint without changing the read.

        The tool middleware calls this after the official ``read_file`` has
        already returned. Everything here is best-effort: a failure cannot
        fail the turn, and nothing is injected into the tool result.
        """
        payload = {key: value for key, value in advice.items() if key != "turn_id"}
        try:
            self.event_bus.emit(
                "harness_file_read_advice", self.session_id,
                turn_id=advice.get("turn_id"), **payload,
            )
        except Exception:  # noqa: BLE001
            pass
        if not (advice.get("repeat") or advice.get("changed")):
            return
        key = (
            f"{advice.get('path')}:{advice.get('first_line')}-{advice.get('last_line')}:"
            f"{advice.get('version')}"
        )
        seen = getattr(self.host, "_read_advice_seen", None)
        if seen is None:
            self.host._read_advice_seen = seen = set()
        if key in seen:
            return
        seen.add(key)
        hint = str(advice.get("hint") or "").strip()
        if hint:
            self.host._append_note(
                f"读取提示（仅提示，不影响本次读取）：{hint}",
                turn_id=advice.get("turn_id"),
            )

    # ---- adapter + loop --------------------------------------------------
    async def run_agent(
        self, session: Session, model_config, api_key: str, turn: Turn, request: Any,
    ) -> None:
        host = self.host
        workspace = Path(session.workspace_path).expanduser() if session.workspace_path else None
        collaboration = self.build_collaboration(request.collaboration_id, turn.id)
        peer_signals = None
        if collaboration is not None:
            peer_signals = lambda target=None: self.manager.peer_signals(
                self.session_id, target, collaboration_id=collaboration.collaboration_id
            )
        memory_context = ""
        memory_authorized = False
        if self.memory_context_provider is not None:
            try:
                memory_context = await self.memory_context_provider(
                    session_id=session.id, task_id=turn.task_id,
                )
                if self.memory_authorized_provider is not None:
                    memory_authorized = bool(self.memory_authorized_provider(session.id))
                else:
                    memory_authorized = bool(memory_context.strip())
            except Exception as exc:  # noqa: BLE001
                self.event_bus.emit("error", self.session_id, message=f"记忆注入失败：{redact(str(exc))}")
        elif self.memory is not None:
            try:
                memory_context = await self.memory.context(session_id=session.id, task_id=turn.task_id)
            except Exception as exc:  # noqa: BLE001
                self.event_bus.emit("error", self.session_id, message=f"记忆注入失败：{redact(str(exc))}")
        # P0-3：历史消息由官方 TieredCompaction 按 context_limit 压缩；这里补上
        # 「每轮重新注入、不经过 compaction」的静态记忆块按窗口预算裁剪。
        if memory_context:
            budget_result = trim_injected_context(
                str(memory_context),
                context_limit=int(getattr(model_config, "context_limit", 128_000) or 128_000),
            )
            memory_context = budget_result.text
            if budget_result.truncated:
                metrics = getattr(self.manager, "metrics", None)
                if metrics is not None:
                    metrics.inc("context_budget.truncated_total")
                    metrics.set_meta("context_budget.last_audit", budget_result.audit())
        # G2：只有任务接力注入验收回调。会话式接力是持续群聊，不存在末位
        # 验收者；否则普通聊天会被强制改写成工程审查并在每轮提交 verdict。
        # 群组载体是 relay 协作，build_collaboration 会故意返回 None（避免暴露
        # send_message），所以这里必须按 collaboration_id 直接反查群组。
        group, group_is_last_speaker = self.build_group_context(request.collaboration_id)
        group_verdict = None
        done_criteria_report = None
        group_file_write = None
        if group is not None and group.handoff == "task":
            async def _report(accepted: bool, reason: str) -> dict[str, Any]:
                return self.manager.record_group_verdict(group.id, session.id, accepted, reason)

            group_verdict = _report

            async def _done_criteria(satisfied: bool, evidence: str = "") -> dict[str, Any]:
                result = self.manager.record_done_criteria_report(
                    group.id, session.id, turn.id,
                    satisfied=satisfied, evidence=evidence,
                )
                planning_service = getattr(self.manager, "planning", None)
                if planning_service is not None and group.task_id:
                    try:
                        stage_result = await planning_service.record_artifact_from_done_criteria(
                            group.task_id, session_id=session.id,
                            evidence=evidence, satisfied=satisfied, turn_id=turn.id,
                        )
                        if stage_result is not None:
                            result = {**result, "stage_sync": stage_result}
                    except Exception as exc:  # noqa: BLE001 - legacy D-1 result must survive
                        self.event_bus.emit(
                            "error", self.session_id,
                            message=f"阶段事件联动失败：{redact(str(exc))}",
                        )
                return result

            done_criteria_report = _done_criteria
            if group.workspace_path:
                def _file_write(path: str, tool: str) -> dict[str, Any]:
                    return self.manager.record_group_file_write(
                        group.id, session.id, turn.id, tool=tool, path=path,
                    )

                group_file_write = _file_write

        async def _user_question(question: str, details: str = "") -> dict[str, Any]:
            """单聊 human-in-the-loop：写会话级 need_info 信号并通知前端等待。"""
            signal = self.repo.groups.add_intent_signal(
                group_id=session.id, session_id=session.id, turn_id=turn.id,
                kind="need_info", reason=question,
                details={
                    "source": "ask_user", "question": question,
                    "details": details or "",
                },
                scope="session",
            )
            self.event_bus.emit(
                "session_status", session.id, status="waiting_user",
                question=question, turn_id=turn.id, signal_id=signal["id"],
            )
            return {"status": "ok", "signal_id": signal["id"], "question": question}

        async def _budget_snapshot() -> dict[str, Any]:
            task_id = turn.task_id or (group.task_id if group is not None else None)
            if not task_id:
                return {"available": False, "reason": "当前会话没有关联任务预算"}
            task = self.repo.tasks.get(task_id)
            report = self.manager.budget.evaluate(task_id)
            if task is None or report is None:
                return {"available": False, "reason": "关联任务不存在", "task_id": task_id}
            usage_key_map = {
                "max_tokens": "total_tokens",
                "max_model_calls": "model_calls",
                "max_tool_calls": "tool_calls",
                "max_wall_seconds": "wall_seconds",
            }
            remaining: dict[str, float] = {}
            for limit_key, usage_key in usage_key_map.items():
                if limit_key in report.limits:
                    remaining[limit_key] = max(
                        0.0, float(report.limits[limit_key]) - float(report.usage.get(usage_key, 0)),
                    )
            return {
                "available": True,
                "task_id": task_id,
                "task_status": task.status,
                "limits": report.limits,
                "usage": report.usage,
                "remaining": remaining,
                "exceeded": [item.to_dict() for item in report.exceeded],
                "blocked": report.blocked,
                "reason": report.reason(),
            }

        # 26：群组范围内人工定义的工具执行能力（可放大、仅群组内生效）与成员分工。
        # 结构化意图：member_intent 支持 legacy 字符串与结构化对象（role/goal/
        # scope/done_criteria/handoff_rule），统一渲染为带标签的分层注入文本。
        group_tool_policy = None
        member_intent = ""
        member_intent_raw: Any = None
        member_thinking: str | None = None
        member_thinking_configured = "off"
        thinking_downgrade_reason: str | None = None
        group_objective = ""
        group_intent_signal = None
        relay_collaboration_id = None
        if group is not None:
            group_tool_policy = self.repo.groups.get_member_policy(group.id, session.id)
            member_intent_raw = self.repo.groups.member_intents(group.id).get(session.id)
            normalized_intent = normalize_intent(member_intent_raw)
            member_intent = render_member_intent(member_intent_raw)
            if isinstance(normalized_intent, dict) and normalized_intent.get("thinking") == "high":
                member_thinking_configured = "high"
            # 成员级二态显式覆盖：群组成员永远传 off/high，不继承模型 params.thinking。
            member_thinking, thinking_downgrade_reason = resolve_member_thinking(
                member_thinking_configured, model_config,
            )
            group_objective = group.objective or ""
            if group.handoff != "message":
                async def _signal(kind: str, reason: str = "", details: Any = None) -> dict[str, Any]:
                    return self.manager.record_intent_signal(
                        group.id, session.id, turn.id, kind, reason, details,
                    )

                group_intent_signal = _signal
        elif request.collaboration_id:
            # D-2：独立 relay 协作（非群组载体）同样允许成员上报 blocked /
            # need_info / handoff，消除「看不懂要干嘛只能产出文本被当成功转发」。
            collab = self.repo.collaborations.get(request.collaboration_id)
            if (
                collab is not None
                and collab.mode == "relay"
                and collab.status == "running"
            ):
                relay_collaboration_id = collab.id
                relay_task = self.repo.tasks.get(collab.task_id) if collab.task_id else None
                group_objective = (
                    (relay_task.goal if relay_task and relay_task.goal else "")
                    or collab.initial_task
                    or ""
                )

                async def _relay_signal(
                    kind: str, reason: str = "", details: Any = None,
                ) -> dict[str, Any]:
                    return self.manager.record_collaboration_intent_signal(
                        collab.id, session.id, turn.id, kind, reason, details,
                    )

                group_intent_signal = _relay_signal

        # G3：执行层权限必须与 ToolRegistry 过滤同源（effective 权限）——
        # 群组 group_tool_policy 放大过的权限此前只对工具清单生效，执行层
        # 仍用原始 session.permissions，导致"注册了但执行 denied"。
        effective_permissions = dict(session.permissions)
        if group_tool_policy:
            for key, value in (group_tool_policy.get("permissions") or {}).items():
                effective_permissions[str(key)] = bool(value)

        planning_service = getattr(self.manager, "planning", None)
        planning_task_id = turn.task_id or (group.task_id if group is not None else None)
        if not planning_task_id and relay_collaboration_id:
            relay_collab = self.repo.collaborations.get(relay_collaboration_id)
            planning_task_id = relay_collab.task_id if relay_collab is not None else None
        stage_context = ""
        stage_sync: dict[str, Any] | None = None
        stage_security_unavailable = False
        if planning_service is not None and planning_task_id:
            try:
                # Push gate performs synchronous Git inspection.  It is an
                # API/display concern, not needed to resolve the turn's gate
                # role, so it must not run Git on the event-loop hot path.
                stage_sync = planning_service.get_stage_sync(
                    planning_task_id, include_push=False,
                )
                from agent_workbench.runtime.task_planning import render_stage_context
                stage_context = render_stage_context(
                    stage_sync, session.id,
                    plan=planning_service.get_task_plan(planning_task_id),
                )
            except Exception as exc:  # noqa: BLE001
                stage_security_unavailable = True
                self.event_bus.emit(
                    "error", self.session_id,
                    message=f"阶段安全上下文查询失败，本轮已降级为只读并禁止写/终端工具：{redact(str(exc))}",
                )
        gate_stage: dict[str, Any] | None = None
        gate_role: str | None = None
        if stage_sync:
            from agent_workbench.runtime.verification import resolve_stage_gate

            gate_stage, gate_role = resolve_stage_gate(stage_sync, session.id)
        verifier_stage = gate_stage if gate_role in ("legacy", "reviewer", "verifier") else None
        verifier_mode = gate_role == "legacy"
        reviewer_gate_mode = gate_role == "reviewer"
        completion_verifier_mode = gate_role == "verifier"
        bound_gate_mode = verifier_mode or reviewer_gate_mode or completion_verifier_mode
        plan_approver_mode = False
        if not bound_gate_mode and planning_service is not None and planning_task_id:
            try:
                plan_approver_mode = bool(
                    planning_service.is_plan_baseline_approver(planning_task_id, session.id)
                )
            except Exception:  # noqa: BLE001 - fail closed below instead of granting producer access
                plan_approver_mode = False
                stage_security_unavailable = True
        causal_slice: dict[str, Any] | None = None
        causal_context = ""
        if bound_gate_mode and planning_service is not None and planning_task_id and verifier_stage:
            try:
                from agent_workbench.runtime.verification import render_causal_context

                causal_slice = planning_service.build_causal_slice(
                    planning_task_id, str(verifier_stage.get("stage_id") or ""),
                    int(verifier_stage.get("current_revision") or 0),
                )
                causal_context = render_causal_context(causal_slice)
            except Exception as exc:  # noqa: BLE001 - slice failure must not crash pipeline
                self.event_bus.emit(
                    "error", self.session_id, message=f"因果一致性切片构建失败：{redact(str(exc))}",
                )
        audit_readonly = False
        if bound_gate_mode:
            # 只读隔离：Reviewer A / Verifier B / legacy verifier 不继承写或终端权限；
            # run_verification 仅在 Reviewer A / legacy verifier 工具集中按白名单放行。
            effective_permissions = {"read": True, "write": False, "terminal": False}
            group_tool_policy = {
                **(group_tool_policy or {}),
                "permissions": {"read": True, "write": False, "terminal": False},
                "allow": [],
                "deny": ["write_file", "apply_patch", "run_command"],
            }
        elif plan_approver_mode:
            # 基线审批 agent 与 verifier 同级只读隔离（不能改文件/跑终端），
            # 只额外允许 decide_task_baseline 工具。
            audit_readonly = True
            effective_permissions = {"read": True, "write": False, "terminal": False, "dangerous": False}
            group_tool_policy = {
                **(group_tool_policy or {}),
                "permissions": {"read": True, "write": False, "terminal": False, "dangerous": False},
                "allow": [],
                "deny": ["write_file", "apply_patch", "run_command"],
            }
        elif group is not None:
            # 审计/评审角色自动只读（不依赖人工手配权限），也不能 commit/push。
            from agent_workbench.runtime.verification import is_readonly_audit_member

            member_role = next(
                (getattr(m, "role", None) for m in self.repo.groups.members(group.id)
                 if getattr(m, "session_id", None) == session.id),
                None,
            )
            stage_roles = (group_tool_policy or {}).get("stage_roles") or {}
            if is_readonly_audit_member(member_role, stage_roles):
                audit_readonly = True
                effective_permissions = {"read": True, "write": False, "terminal": False}
                group_tool_policy = {
                    **(group_tool_policy or {}),
                    "permissions": {"read": True, "write": False, "terminal": False},
                    "allow": [],
                    "deny": ["write_file", "apply_patch", "run_command"],
                }
        if stage_security_unavailable:
            # INV-02: inability to determine gate/stage state must never fall
            # back to the session's original write/terminal permissions.
            from agent_workbench.runtime.turn_policy import (
                READ_ONLY_DENIED_TOOLS,
                fail_closed_permissions,
            )

            effective_permissions = fail_closed_permissions()
            group_tool_policy = {
                **(group_tool_policy or {}),
                "permissions": effective_permissions,
                "allow": [],
                "deny": list(dict.fromkeys([
                    *(group_tool_policy or {}).get("deny", []),
                    *READ_ONLY_DENIED_TOOLS,
                ])),
                "security_fail_closed": True,
            }
        ctx_manager = getattr(self.manager, "context_manager", None)
        pinned_facts = ""
        if ctx_manager is not None:
            try:
                pinned_facts = ctx_manager.build_pinned_block(
                    session.id, turn_id=turn.id, group_id=group.id if group is not None else None,
                )
            except Exception as exc:  # noqa: BLE001
                self.event_bus.emit(
                    "error", self.session_id, message=f"pinned facts 抽取失败：{redact(str(exc))}",
                )
        from agent_workbench.runtime.execution_identity import (
            activate_turn_identity,
            reset_execution_identity,
        )
        from agent_workbench.runtime.turn_policy import policy_hash as compute_policy_hash

        effective_policy_hash = compute_policy_hash(
            effective_permissions,
            deny_tools=(group_tool_policy or {}).get("deny") or [],
            gate_role=gate_role,
            adapter_type=getattr(session, "adapter_type", None),
        )
        # Persist before model/tool execution so a crash leaves the exact
        # runtime-derived policy and assignment binding for the turn.
        execution_identity, identity_token = activate_turn_identity(
            repo=self.repo,
            request=request,
            session=session,
            turn=turn,
            policy_hash=effective_policy_hash,
            task_id=planning_task_id,
            stage=verifier_stage,
            gate_role=gate_role,
        )
        deps = SessionDeps(
            session_id=session.id,
            session_name=session.name,
            workspace_root=workspace,
            permissions=effective_permissions,
            attachments_dir=attachments_dir(),
            policy_hash=effective_policy_hash,
            execution_identity=execution_identity,
            max_output_chars=DEFAULT_MAX_TOOL_OUTPUT_CHARS,
            default_command_timeout=DEFAULT_COMMAND_TIMEOUT,
            collaboration=collaboration,
            peer_signals=peer_signals,
            memory_context=memory_context,
            memory_authorized=memory_authorized,
            side_effects=host._side_effects,
            turn_id=turn.id,
            agent_id=session.agent_id or "",
            read_advice=self.on_read_advice,
            group_id=group.id if group is not None else None,
            group_handoff=group.handoff if group is not None else None,
            group_verdict=group_verdict,
            group_is_last_speaker=group_is_last_speaker,
            done_criteria_report=done_criteria_report,
            group_file_write=group_file_write,
            user_question=_user_question,
            budget_snapshot=_budget_snapshot,
            member_intent=member_intent,
            group_objective=group_objective,
            member_thinking=member_thinking,
            group_intent_signal=group_intent_signal,
            relay_collaboration_id=relay_collaboration_id,
            group_tool_policy=group_tool_policy,
            audit_readonly=audit_readonly,
            plan_approver_mode=plan_approver_mode,
            canvas_service=getattr(self.manager, "canvas_service", None),
            context_manager=ctx_manager,
            pinned_facts=pinned_facts,
            planning=planning_service,
            planning_task_id=planning_task_id,
            stage_context=stage_context,
            verifier_mode=verifier_mode,
            reviewer_gate_mode=reviewer_gate_mode,
            completion_verifier_mode=completion_verifier_mode,
            stage_gate_role=gate_role,
            verifier_stage_id=(verifier_stage or {}).get("stage_id"),
            verifier_revision=(verifier_stage or {}).get("current_revision"),
            verifier_baseline_commit=(verifier_stage or {}).get("baseline_commit"),
            verifier_commit_sha=str(((causal_slice or {}).get("artifact") or {}).get("commit_sha") or "").strip() or None,
            permission_service=getattr(self.manager, "permission_service", None),
            permission_repo=self.repo.permissions,
            session_repo=self.repo.sessions,
            tool_grant_audit=lambda call_id, meta: host._tool_grant_meta.__setitem__(
                call_id, dict(meta or {}),
            ),
            causal_slice=causal_slice,
            causal_context=causal_context,
        )
        # 结构化意图审计：把本轮实际注入的总目标 / 成员意图 / 本轮 ask /
        # 完成判据写入 context_manifests.intent_audit_json；结构化意图缺
        # goal 或 done_criteria 时发告警事件（不阻断执行）。
        if group is not None:
            try:
                audit = audit_injection(
                    raw_intent=member_intent_raw,
                    group_objective=group_objective,
                    handoff=group.handoff,
                    round_no=int(group.round_no or 0),
                    effective_thinking=member_thinking,
                    downgraded_reason=thinking_downgrade_reason,
                )
                record_group_intent_audit(
                    self.repo, turn_id=turn.id, session_id=session.id, audit=audit,
                )
                if audit.get("has_intent") and not audit.get("passed"):
                    self.event_bus.emit(
                        "group", None, status="intent_audit_warning",
                        group_id=group.id, member_session_id=session.id,
                        legacy=bool(audit.get("legacy")),
                        missing=list(audit.get("missing") or []), turn_id=turn.id,
                    )
            except Exception as exc:  # noqa: BLE001
                self.event_bus.emit(
                    "error", self.session_id,
                    message=f"意图注入审计失败：{redact(str(exc))}",
                )
            # 运行期降级警告按「成员 + 配置/模型变化签名」去重，避免长对话每轮刷屏；
            # 配置或模型恢复/变化后清除签名，下一次降级可再次提示。
            signatures = getattr(self.manager, "_thinking_downgrade_signatures", None)
            if not isinstance(signatures, dict):
                signatures = {}
                try:
                    setattr(self.manager, "_thinking_downgrade_signatures", signatures)
                except Exception:  # noqa: BLE001
                    signatures = {}
            key = (group.id, session.id)
            if thinking_downgrade_reason:
                caps_sig = json.dumps(
                    model_config.capabilities or {}, sort_keys=True, ensure_ascii=False, default=str,
                )
                signature = "|".join((
                    str(getattr(model_config, "id", "") or ""),
                    str(getattr(model_config, "provider", "") or ""),
                    str(getattr(model_config, "model_id", "") or ""),
                    member_thinking_configured,
                    caps_sig,
                ))
                if signatures.get(key) != signature:
                    signatures[key] = signature
                    self.event_bus.emit(
                        "group", None, status="thinking_downgraded",
                        group_id=group.id, member_session_id=session.id, turn_id=turn.id,
                        model_config_id=getattr(model_config, "id", None),
                        provider=getattr(model_config, "provider", None),
                        model_id=getattr(model_config, "model_id", None),
                        configured_thinking=member_thinking_configured,
                        effective_thinking=member_thinking,
                        downgraded_reason=thinking_downgrade_reason,
                    )
            else:
                signatures.pop(key, None)
        host._read_advice_seen = set()
        conversation = (
            None
            if session.adapter_type in ("codex", "web_playwright")
            else await self.conversations.load(session.id)
        )
        host._guard = self.build_guard(turn)
        if conversation is not None and ctx_manager is not None:
            cm_result = None
            try:
                cm_result = await ctx_manager.before_turn(
                    session_id=session.id, turn_id=turn.id, conversation=conversation,
                    model_config=model_config, api_key=api_key, deps=deps,
                )
            except Exception as exc:  # noqa: BLE001
                self.event_bus.emit(
                    "error", self.session_id, message=f"turn 边界上下文整理失败：{redact(str(exc))}",
                )
            if isinstance(cm_result, dict) and cm_result.get("action") == "blocked":
                from agent_workbench.runtime.context_manager import ContextForceBlockedError

                reason = str(cm_result.get("reason") or "force_blocked")
                retry_after_s = float(cm_result.get("retry_after_s") or 0.0)
                cooldown_left = int(retry_after_s + 0.999) if retry_after_s > 0 else 0
                if reason == "cooldown_still_over_limit":
                    # 冷却期内不再重复弹全局 toast，但本次调用方必须有明确反馈：
                    # 原因 + 冷却剩余秒数，避免用户误以为消息被静默吞掉。
                    message = (
                        "上下文仍超过强制保护阈值，当前处于阻断冷却期"
                        f"（剩余约 {cooldown_left} 秒）；本轮未调用模型，"
                        "冷却结束后会自动重试强制压缩，或可在 设置 → 上下文管理 开启「暂停自动压缩」并缩短上下文"
                    )
                else:
                    message = (
                        "上下文已达强制保护阈值且压缩未能生效"
                        f"（{reason}），本轮模型调用已暂停"
                    )
                    if cooldown_left > 0:
                        message += f"；阻断冷却剩余约 {cooldown_left} 秒"
                raise ContextForceBlockedError(
                    message,
                    reason=reason,
                    retry_after_s=retry_after_s,
                    tokens=cm_result.get("tokens"),
                )
        adapter = create_adapter(
            session.adapter_type,
            session=session,
            model_config=model_config,
            api_key=api_key,
            deps=deps,
            conversation=conversation,
            inference_semaphore=self.semaphore,
            turn_id=turn.id,
            side_effect_state_provider=self.read_side_effect_state,
        )
        host._adapter = adapter
        assistant_text: list[str] = []

        def on_adapter_event(event: AdapterEvent) -> None:
            if event.kind == "text_delta":
                delta = str(event.data.get("text") or "")
                if delta:
                    assistant_text.append(delta)
                    host._partial_text.append(delta)
                    self.event_bus.emit("assistant_delta", self.session_id, turn_id=turn.id, text=delta)
            elif event.kind == "tool_call":
                host._on_tool_call(turn, event.data)
            elif event.kind == "tool_result":
                host._on_tool_result(turn, event.data)
            elif event.kind == "approval":
                host._on_codex_approval(turn, event.data)
            elif event.kind == "adapter_retry":
                self.event_bus.emit("adapter_retry", self.session_id, turn_id=turn.id, **event.data)
            elif event.kind == "failed":
                self.event_bus.emit("failed", self.session_id, turn_id=turn.id, **event.data)
            elif event.kind == "warning":
                message = str(event.data.get("message") or "").strip()
                if message:
                    label = "Codex" if session.adapter_type == "codex" else "Web"
                    self.event_bus.emit("error", self.session_id, message=f"{label}：{redact(message)}")

        adapter.set_event_handler(on_adapter_event)
        try:
            await adapter.send_message(request.text)
            await adapter.wait_for_completion()
        except Exception:
            adapter_state = getattr(adapter, "connection_state", "unknown")
            if adapter_state != "unknown":
                self.lifecycle.set_connection(str(adapter_state))
            raise
        finally:
            host._adapter = None
            reset_execution_identity(identity_token)
        if host._guard_fatal is not None:
            raise GuardBlockedError(host._guard_fatal)

        output = await adapter.get_output()
        if not output.strip():
            output = "".join(assistant_text)
        if not output.strip():
            raise RuntimeError("模型运行结束但没有返回最终结果")
        usage = adapter.usage_dict() if hasattr(adapter, "usage_dict") else {}
        final_result = getattr(adapter, "result", None)

        if self.usage_record_provider is not None and usage:
            try:
                recorded = self.usage_record_provider(
                    session_id=self.session_id,
                    provider=model_config.provider,
                    model=model_config.model_id,
                    usage=usage,
                    task_id=turn.task_id,
                )
                # 提供商可以是同步实现（AppService.record_usage 是同步写库），
                # 直接 await 会把返回的 None 当协程，导致每轮用量记录失败。
                if inspect.isawaitable(recorded):
                    await recorded
            except Exception as exc:  # noqa: BLE001
                self.event_bus.emit("error", self.session_id, message=f"用量记录失败：{redact(str(exc))}")
        if host._guard is not None:
            host._guard.note_turn_progress(True)

        msg = self.repo.messages.add(
            message_id=new_id("msg"), session_id=self.session_id, turn_id=turn.id,
            role=MessageRole.ASSISTANT.value, kind=MessageKind.TEXT.value, content=output,
            metadata={"usage": usage},
        )
        self.lifecycle.finish_completed(turn, usage, output_message_id=msg.id)
        if final_result is not None:
            try:
                await self.conversations.save(final_result)
            except Exception as exc:  # noqa: BLE001
                self.event_bus.emit("error", self.session_id, message=f"会话历史保存失败：{redact(str(exc))}")
        if ctx_manager is not None and conversation is not None:
            try:
                turn_conversation = getattr(final_result, "conversation", None) or conversation
                await ctx_manager.after_turn(
                    session_id=session.id, conversation=turn_conversation,
                    model_config=model_config, api_key=api_key, deps=deps,
                )
            except Exception as exc:  # noqa: BLE001
                self.event_bus.emit(
                    "error", self.session_id, message=f"turn 结束后上下文预压缩调度失败：{redact(str(exc))}",
                )
        if self.memory is not None and turn.task_id:
            try:
                await self.memory.append_task_handoff(
                    turn.task_id, turn_id=turn.id, session_id=self.session_id, output=output,
                )
            except Exception as exc:  # noqa: BLE001
                self.event_bus.emit("error", self.session_id, message=f"共享记忆写入失败：{redact(str(exc))}")
        # F2: deterministic turn summary auto-recorded into the session's own
        # space. Runtime-owned target, no grant, no model call. Failures are
        # logged/error-only and must not block turn finalization.
        if self.memory_record_provider is not None:
            try:
                await self.memory_record_provider(
                    session_id=self.session_id, turn_id=turn.id,
                    user_text=request.text, assistant_text=output,
                    tool_names=host._turn_tool_names,
                )
            except Exception as exc:  # noqa: BLE001
                self.event_bus.emit("error", self.session_id, message=f"自动记录失败：{redact(str(exc))}")
        self.event_bus.emit("message_added", self.session_id, message=dataclasses.asdict(msg))
        self.event_bus.emit("assistant_done", self.session_id, turn_id=turn.id, text=output)
        from agent_workbench.domain.enums import TurnStatus

        self.event_bus.emit(
            "turn_finished", self.session_id, turn_id=turn.id,
            status=TurnStatus.COMPLETED.value, usage=usage,
            collaboration_id=request.collaboration_id,
            chain_depth=turn.chain_depth, trace_id=turn.trace_id,
            correlation_id=turn.correlation_id, causation_id=turn.causation_id,
            root_turn_id=turn.root_turn_id,
        )
        self.lifecycle.set_connection("connected")
        self.lifecycle.set_status(SessionStatus.IDLE.value)

        if request.delivery_id:
            self.bus.mark_completed(request.delivery_id)
        await self.notify_manager_completed(turn, output, final_result)

    # ---- tool loop -------------------------------------------------------
    def guard_side_effect(self, tool_name: str) -> str:
        if tool_name in {"git_status", "read_file", "list_files", "search_files"}:
            return "read"
        if tool_name == "run_command":
            return "command"
        if tool_name in {"write_file", "apply_patch"}:
            return "write"
        return "unknown"

    def on_tool_call(self, turn: Turn, data: dict[str, Any]) -> None:
        import time

        from agent_workbench.domain.enums import SessionStatus, ToolCallStatus
        from agent_workbench.runtime.guard import ExecutionGuard
        from agent_workbench.runtime.side_effects import SIDE_EFFECT_TOOLS

        host = self.host
        if self.check_mid_turn_budget(turn, phase="tool_call"):
            return
        call_id = str(data.get("call_id") or new_id("call"))
        args = data.get("args") if isinstance(data.get("args"), dict) else {"raw": str(data.get("args"))}
        host._tool_started[call_id] = time.perf_counter()
        host._turn_tool_calls += 1
        tool_name = str(data.get("tool_name") or "unknown")
        host._turn_tool_names.append(tool_name)

        guard = host._guard
        fingerprint: str | None = None
        if guard is not None:
            decision = guard.before_tool(
                tool_name, args, side_effect=self.guard_side_effect(tool_name),
            )
            fingerprint = ExecutionGuard.tool_fingerprint(tool_name, args)
            host._tool_fingerprints[call_id] = fingerprint
            # A04：结果回调需要原始 args 才能算"读取目标"，这里按 call_id 暂存。
            host._tool_args[call_id] = args
            if not decision.allowed:
                self.handle_guard_denied(turn, call_id, tool_name, args, decision, fingerprint)
                return

        call = self.repo.tool_calls.start(
            tool_call_id=new_id("tc"),
            session_id=self.session_id,
            turn_id=turn.id,
            call_id=call_id,
            tool_name=tool_name,
            args=args,
            task_id=turn.task_id,
        )
        if tool_name in SIDE_EFFECT_TOOLS:
            try:
                assert host._side_effects is not None
                effect = host._side_effects.reserve(tool_name, args, call_id)
                if effect is not None:
                    if effect.status == "succeeded":
                        self.event_bus.emit(
                            "tool_effect", self.session_id, turn_id=turn.id,
                            status="duplicate_detected", tool_name=tool_name,
                            idempotency_key=effect.idempotency_key,
                            policy=effect.policy,
                        )
                    host._tool_effects[call_id] = effect.idempotency_key
            except Exception as exc:  # noqa: BLE001
                self.event_bus.emit(
                    "error", self.session_id,
                    message=f"外部副作用审计写入失败：{redact(str(exc))}",
                )
        self.lifecycle.set_status(SessionStatus.TOOL.value)
        self.event_bus.emit("tool_call", self.session_id, turn_id=turn.id, tool_call=dataclasses.asdict(call))

    def handle_guard_denied(
        self,
        turn: Turn,
        call_id: str,
        tool_name: str,
        args: dict[str, Any],
        decision: Any,
        fingerprint: str,
    ) -> None:
        """Record a guard denial and feed it back to the model as a tool result.

        The denied call never reaches a real external operation. Two
        consecutive repeated-read blocks stop the turn as FAILED.
        """
        import asyncio

        from agent_workbench.domain.enums import ToolCallStatus
        from agent_workbench.providers.errors import build_catalog_error

        host = self.host
        call = self.repo.tool_calls.start(
            tool_call_id=new_id("tc"),
            session_id=self.session_id,
            turn_id=turn.id,
            call_id=call_id,
            tool_name=tool_name,
            args=args,
            task_id=turn.task_id,
        )
        self.repo.tool_calls.finish(
            session_id=self.session_id,
            call_id=call_id,
            status=ToolCallStatus.DENIED.value,
            result_text=decision.message_zh,
            error=decision.reason,
        )
        host._tool_started.pop(call_id, None)
        host._tool_args.pop(call_id, None)
        if host._guard is not None:
            host._guard.note_tool_result(fingerprint, progressed=False)

        self.event_bus.emit(
            "tool_result", self.session_id, turn_id=turn.id,
            tool_call=dataclasses.asdict(call),
            content={"status": "denied", "reason": decision.reason, "message_zh": decision.message_zh},
            outcome="denied",
        )

        fatal = decision.kind in {"loop_blocked", "step_limit"}
        if decision.kind == "repeat_blocked":
            host._guard_repeat_streak += 1
            if host._guard_repeat_streak >= 2:
                fatal = True
        else:
            host._guard_repeat_streak = 0

        if fatal:
            model_config = host._current_model_config
            error = build_catalog_error(
                "ToolExecution",
                code=f"guard_{decision.kind}",
                message_raw=decision.message_zh,
                provider=getattr(model_config, "provider", None),
                model=getattr(model_config, "model_id", None),
                session_id=self.session_id,
                turn_id=turn.id,
                explanation_zh=decision.message_zh,
            )
            host._guard_fatal = error
            adapter = host._adapter
            if adapter is not None:
                asyncio.create_task(adapter.cancel())

    def on_tool_result(self, turn: Turn, data: dict[str, Any]) -> None:
        import json
        import time

        from agent_workbench.domain.enums import ToolCallStatus
        from agent_workbench.tools.workspace_tools import is_no_workspace_reason

        host = self.host
        call_id = str(data.get("call_id") or "")
        content = data.get("content")
        text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, default=str)
        payload = _parse_payload(text)
        status = str(payload.get("status") or ("denied" if data.get("outcome") == "denied" else "success"))
        if status in ("failed", "failure"):
            status = ToolCallStatus.ERROR.value
        # 适配器可能没有结构化 payload：工具不存在（模型幻觉工具）与参数校验失败
        # 都由 pydantic-ai 以"文本结果"返回，不能因为拿不到 status 字段就记成成功。
        # 未识别的工具名字形由运行时给出（见 pydantic-ai 的 Unknown tool 提示），
        # 参数校验失败是 pydantic 的 ValidationError 列表（not {"type","loc","msg"}）。
        if status == ToolCallStatus.SUCCESS.value and not payload:
            if _is_unknown_tool_text(text):
                status = ToolCallStatus.DENIED.value
            elif _is_validation_error_text(text):
                status = ToolCallStatus.ERROR.value
        if status not in {s.value for s in ToolCallStatus}:
            status = ToolCallStatus.SUCCESS.value
        error = payload.get("error")
        if status == ToolCallStatus.DENIED.value and is_no_workspace_reason(str(error or "")):
            tool_name = str(payload.get("tool") or data.get("tool_name") or "unknown")
            self.event_bus.emit(
                "workspace_required", self.session_id, turn_id=turn.id,
                tool_name=tool_name, reason=str(error or ""),
            )
        started = host._tool_started.pop(call_id, None)
        duration = int((time.perf_counter() - started) * 1000) if started else payload.get("duration_ms")
        # P0-1：落库前再套一层更大的存储上限（例如原生 Codex 工具事件可能
        # 绕过 registry 截断）；payload 解析仍用原文，不影响状态判定。
        stored_text = cap_tool_output(text, limit=DEFAULT_MAX_TOOL_RESULT_STORE_CHARS)
        if stored_text is not text:
            metrics = getattr(self.manager, "metrics", None)
            if metrics is not None:
                metrics.inc("tool_output.store_capped_total")
        self.repo.tool_calls.finish(
            session_id=self.session_id,
            call_id=call_id,
            status=status,
            stdout=payload.get("stdout"),
            stderr=payload.get("stderr"),
            exit_code=payload.get("exit_code"),
            result_text=stored_text,
            error=payload.get("error"),
            duration_ms=duration if isinstance(duration, int) else None,
            attachment_path=payload.get("attachment_path"),
        )
        grant_meta = host._tool_grant_meta.pop(call_id, {}) if hasattr(host, "_tool_grant_meta") else {}
        grant_id = payload.get("grant_id") or grant_meta.get("grant_id")
        grant_revoked_mid_turn = bool(
            payload.get("grant_revoked_mid_turn")
            or grant_meta.get("grant_revoked_mid_turn")
        )
        if grant_id or grant_revoked_mid_turn:
            self.repo.tool_calls.record_grant_audit(
                session_id=self.session_id,
                call_id=call_id,
                grant_id=grant_id,
                grant_revoked_mid_turn=grant_revoked_mid_turn,
            )
        effect_key = host._tool_effects.pop(call_id, None)
        if effect_key:
            effect_status = "succeeded" if status == ToolCallStatus.SUCCESS.value else (
                "denied" if status == ToolCallStatus.DENIED.value else "failed"
            )
            if host._side_effects is not None:
                host._side_effects.finish(
                    effect_key, status=effect_status, result=text[:8_000],
                    error=payload.get("error"),
                )
            else:
                self.repo.external_effects.finish(
                    idempotency_key=effect_key,
                    status=effect_status,
                    result=text[:8_000],
                    error=payload.get("error"),
                )
        row = self.repo.db.query_one(
            "SELECT * FROM tool_calls WHERE session_id=? AND call_id=?",
            (self.session_id, call_id),
        )
        if row is not None:
            from agent_workbench.storage.repositories import _tool_call  # local import keeps mapping in one place
            self.event_bus.emit("tool_result", self.session_id, turn_id=turn.id, tool_call=dataclasses.asdict(_tool_call(row)))
        if host._guard is not None:
            fingerprint = host._tool_fingerprints.pop(call_id, None)
            if fingerprint is not None:
                # A04：把"工具调用成功"与"获得了新证据"分开。
                # 读取类工具用 请求目标 + 内容摘要 判定；其它工具沿用成功且有输出。
                args = host._tool_args.pop(call_id, None) or {}
                tool_name = str(payload.get("tool") or data.get("tool_name") or "unknown")
                request_key = host._guard.read_request_key(tool_name, args)
                if request_key is not None:
                    digest = host._guard.content_digest(text) if status == ToolCallStatus.SUCCESS.value else None
                    host._guard.note_tool_result(
                        fingerprint, progressed=bool(digest), request_key=request_key,
                        content_digest=digest,
                    )
                else:
                    progressed = status == ToolCallStatus.SUCCESS.value and bool(text.strip())
                    host._guard.note_tool_result(fingerprint, progressed=progressed)
        # The next event in a Pydantic AI run is another model request. Check
        # here, not only after the whole Turn, so a tool loop cannot continue
        # indefinitely past the Task budget.
        self.check_mid_turn_budget(turn, phase="tool_result")

    def on_codex_approval(self, turn: Turn, data: dict[str, Any]) -> None:
        """Codex asks its client to approve a command/patch; we answer by policy.

        The decision must be visible: a user who granted terminal permission
        deserves to see exactly what ran without a prompt.
        """
        kind = str(data.get("approval_kind") or data.get("kind") or "approval")
        decision = str(data.get("decision") or "")
        summary = str(data.get("summary") or "").strip()
        label = {
            "command": "执行命令",
            "file_change": "修改文件",
            "permissions": "额外权限",
            "user_input": "请求补充信息",
        }.get(kind, kind)
        verdict = {
            "accept": "已允许",
            "decline": "已拒绝",
            "granted": "已授予",
            "declined": "已拒绝",
            "auto_answer": "已自动答复",
        }.get(decision, decision)
        text = f"Codex 审批（{label}）：{summary} → {verdict}"
        self.host._append_note(text, turn_id=turn.id)
        self.event_bus.emit(
            "codex_approval", self.session_id, turn_id=turn.id,
            kind=kind, decision=decision, summary=summary,
        )

    def check_mid_turn_budget(self, turn: Turn, *, phase: str) -> bool:
        import asyncio

        host = self.host
        if not turn.task_id or host._budget_stop:
            return False
        provisional: dict[str, int] = {}
        if phase == "tool_result":
            # All completed tool calls are already persisted, but the current
            # Turn's model-request count is not. At least one request produced
            # each completed tool call, and one more request is about to run.
            # This is a conservative lower bound, not exact token usage.
            provisional["model_calls"] = host._turn_tool_calls + 1
        report = self.manager.check_task_budget(
            turn.task_id, pause=True, stop_workers=False, provisional=provisional,
        )
        if report is None or not report.blocked:
            return False
        host._budget_stop = True
        host._append_note(
            f"任务预算在轮次内达到上限，已暂停：{report.reason()}",
            turn_id=turn.id,
        )
        request = host._current_request
        if request is not None and request.delivery_id:
            self.bus.requeue(request.delivery_id, f"预算暂停：{report.reason()}")
        adapter = host._adapter
        if adapter is not None:
            asyncio.create_task(adapter.cancel())
        return True


def _parse_payload(text: str) -> dict[str, Any]:
    import json

    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _is_unknown_tool_text(text: str) -> bool:
    """模型请求了不存在的工具时，框架返回纯文本提示，应视为被拒绝而非成功。"""
    head = text.strip().lower()
    return head.startswith("unknown tool") or "unknown tool name" in head[:200]


def _is_validation_error_text(text: str) -> bool:
    """工具参数校验失败时，pydantic 返回 [{type, loc, msg}, ...]，应视为错误。"""
    import json

    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return False
    if not isinstance(value, list) or not value:
        return False
    markers = {"type", "loc", "msg"}
    return all(isinstance(item, dict) and markers.issubset(item) for item in value)
