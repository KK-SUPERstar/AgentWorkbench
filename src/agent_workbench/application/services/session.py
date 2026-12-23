"""Session domain: session rows, workspace binding rules and permissions.

R2.2 batches 4-5. This service owns the "what is a Session allowed to be"
rules: adapter route, workspace-scoped grants, busy-state guards. It never
drives a Turn — that is TurnLifecycle / ExecutionPipeline under R2.4-R2.5.
"""

from __future__ import annotations

import dataclasses
from typing import Any

from agent_workbench.application.service_base import ServiceBase, resolve_workspace
from agent_workbench.application.workspace_service import ensure_default_workspace, validate_workspace
from agent_workbench.domain.entities import (
    AGENT_MODE_AGENT,
    AGENT_MODE_CHAT_REVIEWER,
    AGENT_EXECUTION_MODES,
    CHAT_REVIEWER_PERMISSIONS,
    AgentProfile,
    REVIEWER_SLOT_A,
    REVIEWER_SLOT_B,
    REVIEWER_SLOT_NONE,
    REVIEWER_SLOTS,
    Session,
)
from agent_workbench.domain.enums import DEFAULT_PERMISSIONS, SessionStatus
from agent_workbench.utils.ids import new_id

#: A session may not change model or workspace while it owns a running Turn.
_BUSY_STATUSES = (SessionStatus.RUNNING.value, SessionStatus.QUEUED.value, SessionStatus.TOOL.value)
#: Grants that only make sense with a workspace attached.
_WORKSPACE_SCOPED_PERMISSIONS = ("write", "terminal")


def _normalize_execution_mode(mode: str | None, reviewer_slot: str | None) -> tuple[str, str]:
    execution_mode = str(mode or AGENT_MODE_AGENT).strip()
    slot = str(reviewer_slot or "").strip()
    if execution_mode not in AGENT_EXECUTION_MODES:
        raise ValueError("执行模式必须是 agent 或 chat_reviewer")
    if slot not in REVIEWER_SLOTS:
        raise ValueError("审核者槽位必须为空、reviewer_a 或 reviewer_b")
    if execution_mode == AGENT_MODE_AGENT:
        return AGENT_MODE_AGENT, REVIEWER_SLOT_NONE
    if slot not in (REVIEWER_SLOT_A, REVIEWER_SLOT_B):
        raise ValueError("纯 Chat 审核者必须选择 reviewer_a 或 reviewer_b")
    return execution_mode, slot


def _chat_reviewer_request_violations(permissions: dict[str, bool] | None) -> list[str]:
    requested = permissions or {}
    return [key for key in ("write", "terminal", "dangerous") if bool(requested.get(key))]


class SessionService(ServiceBase):
    """Owns Session lifecycle and the permission/workspace invariants."""

    domain = "session"

    _BUSY_STATUSES = _BUSY_STATUSES
    _WORKSPACE_SCOPED_PERMISSIONS = _WORKSPACE_SCOPED_PERMISSIONS

    def __init__(
        self,
        *,
        repo: Any,
        runtime: Any | None = None,
        event_bus: Any | None = None,
        models: Any | None = None,
    ) -> None:
        super().__init__(repo=repo, runtime=runtime, event_bus=event_bus)
        # Session creation resolves the route placeholder rows, so it reuses the
        # Model domain instead of duplicating the codex/web id checks.
        self.models = models

    def list_sessions(self, *, include_archived: bool = False, search: str = "") -> list[Session]:
        return self.repo.sessions.list(include_archived=include_archived, search=search)

    def get_session(self, session_id: str) -> Session | None:
        return self.repo.sessions.get(session_id)

    def create_session(
        self,
        *,
        name: str,
        model_config_id: str | None = None,
        workspace_path: str | None = None,
        system_prompt: str = "",
        permissions: dict[str, bool] | None = None,
        memory_enabled: bool = False,
        adapter_type: str | None = None,
        web_account_id: str | None = None,
        agent_id: str | None = None,
        session_overrides: dict[str, Any] | None = None,
        tool_policy: dict[str, Any] | None = None,
        memory_scope: str | None = None,
        allow_permission_elevation: bool = False,
        context_kind: str = "task",
        parent_group_session_id: str | None = None,
    ) -> Session:
        agent = self.repo.agents.get(agent_id) if agent_id else None
        if agent_id and agent is None:
            raise KeyError("Agent 不存在")
        if agent is not None and agent.archived:
            raise ValueError("归档 Agent 不能创建新会话")

        is_chat_reviewer = bool(
            agent is not None and agent.execution_mode == AGENT_MODE_CHAT_REVIEWER
        )
        if is_chat_reviewer:
            if workspace_path:
                raise ValueError("纯 Chat 审核者会话不能绑定工作目录")
            if tool_policy:
                raise ValueError("纯 Chat 审核者不能配置工具策略")
            if _chat_reviewer_request_violations(permissions):
                raise ValueError("纯 Chat 审核者不能提升写入、终端或危险权限")

        # A Session cannot silently change adapter type: that is a runtime
        # boundary owned by the Agent profile. Without an Agent, the explicit
        # legacy value is still honored.
        resolved_adapter = agent.adapter_type if agent is not None else (adapter_type or "pydantic_ai")
        if resolved_adapter not in ("pydantic_ai", "codex", "web_playwright"):
            raise ValueError("可用路线：API Agent、Native Agent（Codex）、Web Agent；A2A 仅保留")

        web_account = None
        if resolved_adapter == "codex":
            model = self.models.ensure_codex_model()
            model_config_id = model.id
        elif resolved_adapter == "web_playwright":
            from agent_workbench.adapters.web_profiles import WebAccountStore

            if not web_account_id:
                raise ValueError("Web Agent 必须选择一个 Web 账号")
            web_account = WebAccountStore().get(web_account_id)
            if web_account is None:
                raise ValueError("所选 Web 账号不存在")
            model = self.models.ensure_web_model()
            model_config_id = model.id
        else:
            requested_model_id = model_config_id or (agent.model_config_id if agent else "")
            model = self.repo.models.get(requested_model_id)
            if model is None:
                raise KeyError("模型配置不存在")
            if self.models.is_route_placeholder(model):
                # Guards the UI too: an API route must never bind the Codex/Web
                # placeholder row, or the session would claim one adapter and
                # be handed another at run time.
                raise ValueError("该模型行属于 Codex / Web 路线占位，不能用于 API Agent")
            model_config_id = model.id

        workspace = None if is_chat_reviewer else resolve_workspace(
            workspace_path if workspace_path is not None else (agent.default_workspace if agent else None)
        )

        base_permissions = dict(agent.permissions if agent else DEFAULT_PERMISSIONS)
        perms = dict(base_permissions)
        if permissions:
            for key, value in permissions.items():
                enabled = bool(value)
                if enabled and not bool(base_permissions.get(key, False)) and not allow_permission_elevation:
                    raise ValueError(
                        f"权限提升需要独立授权：Agent 默认未开启 {key}，Session 不能直接放宽"
                    )
                if enabled or bool(base_permissions.get(key, False)):
                    perms[key] = enabled
        if is_chat_reviewer:
            perms = dict(CHAT_REVIEWER_PERMISSIONS)
        if not workspace and (perms.get("write") or perms.get("terminal")):
            raise ValueError("开启写入或终端权限前必须选择工作目录")

        overrides = dict(session_overrides or {})
        if system_prompt.strip():
            overrides.setdefault("system_prompt_append", system_prompt.strip())
        if model_config_id and agent and model_config_id != agent.model_config_id:
            overrides.setdefault("model_config_id", model_config_id)
        if workspace_path:
            overrides.setdefault("workspace_path", workspace)
        if permissions and not is_chat_reviewer:
            overrides.setdefault("permissions", dict(permissions))
        if tool_policy and not is_chat_reviewer:
            overrides.setdefault("tool_policy", dict(tool_policy))
        if not workspace and resolved_adapter in ("codex", "web_playwright"):
            # 允许创建但显式降级：文件/命令任务在执行时明确失败，不静默落到进程 cwd。
            overrides.setdefault("workspace_required", True)

        effective_tool_policy = {} if is_chat_reviewer else dict(agent.tool_policy if agent else {})
        if tool_policy and not is_chat_reviewer:
            effective_tool_policy.update(tool_policy)
        if not is_chat_reviewer:
            effective_tool_policy.update(dict(overrides.get("tool_policy") or {}))
        effective_scope = memory_scope or (agent.memory_scope if agent else "session")
        if effective_scope not in ("session", "agent", "workspace", "collaboration"):
            raise ValueError("memory_scope 必须是 session/agent/workspace/collaboration")

        effective_prompt = agent.system_prompt if agent else ""
        append = str(overrides.get("system_prompt_append") or "").strip()
        if append:
            effective_prompt = (effective_prompt.rstrip() + "\n\n" + append).strip()

        default_name = f"Web · {web_account.label}" if web_account is not None else "未命名会话"
        session_name = name.strip() or default_name

        # Backward compatibility: old callers that know nothing about Agents
        # still get a private Legacy Agent, never a null agent_id.
        if agent is None:
            agent = AgentProfile(
                id=new_id("agent"),
                name=f"{session_name} 的配置",
                role="worker",
                model_config_id=model.id,
                adapter_type=resolved_adapter,
                system_prompt=effective_prompt,
                tool_policy=effective_tool_policy,
                permissions=perms,
                default_workspace=workspace,
                memory_scope=effective_scope,
            )
            self.repo.agents.create(agent)

        session = Session(
            id=new_id("sess"),
            name=session_name,
            model_config_id=model.id,
            model_snapshot=model.snapshot(),
            workspace_path=workspace,
            system_prompt=effective_prompt,
            permissions=perms,
            memory_enabled=memory_enabled,
            status=SessionStatus.IDLE.value,
            adapter_type=resolved_adapter,
            agent_id=agent.id,
            agent_snapshot=agent.snapshot(),
            session_overrides=overrides,
            tool_policy=effective_tool_policy,
            memory_scope=effective_scope,
            context_kind=context_kind,
            parent_group_session_id=parent_group_session_id,
        )
        self.repo.sessions.create(session)
        if permissions and allow_permission_elevation:
            for key, value in permissions.items():
                if bool(value) and not bool(base_permissions.get(key, False)):
                    self.repo.sessions.grant_permission(
                        session.id, key, granted_by="user",
                        reason="创建会话时显式允许权限提升",
                    )
        if web_account is not None:
            from agent_workbench.adapters.web_profiles import WebSessionStore

            WebSessionStore().bind(session.id, web_account.id)
        self.runtime.ensure_worker(session.id)
        self.event_bus.emit("session_created", session.id, session=dataclasses.asdict(session))
        return session

    def update_session(self, session: Session) -> Session:
        current = self.repo.sessions.get(session.id)
        if current is None:
            raise KeyError("会话不存在")
        if session.model_config_id != current.model_config_id:
            if current.status not in (SessionStatus.IDLE.value, SessionStatus.FAILED.value):
                raise ValueError("会话繁忙，切换模型需在空闲时进行")
            model = self.repo.models.get(session.model_config_id)
            if model is None:
                raise KeyError("模型配置不存在")
            if session.adapter_type == "pydantic_ai" and self.models.is_route_placeholder(model):
                raise ValueError("该模型行属于 Codex / Web 路线占位，不能用于 API Agent")
            session.model_snapshot = model.snapshot()
        workspace_changed = (session.workspace_path or None) != (current.workspace_path or None)
        if workspace_changed:
            if current.status not in (SessionStatus.IDLE.value, SessionStatus.FAILED.value):
                raise ValueError("会话繁忙，请等待当前任务结束后再切换工作目录")
        if session.workspace_path:
            path = resolve_workspace(session.workspace_path)
            session.workspace_path = path
        else:
            session.workspace_path = None
        if workspace_changed:
            # 换根 / 清空都要撤销写与终端授权，不能残留「无目录 + 提权」组合。
            self.revoke_workspace_scoped_permissions(session)
        if not session.workspace_path and (session.permissions.get("write") or session.permissions.get("terminal")):
            raise ValueError("开启写入或终端权限前必须选择工作目录")
        updated = self.repo.sessions.update(session)
        self.event_bus.emit("session_updated", session.id, session=dataclasses.asdict(updated))
        return updated

    def revoke_workspace_scoped_permissions(self, session: Session) -> list[str]:
        """Revoke write/terminal grants and reset those flags to Agent defaults.

        Shared by workspace switch, workspace removal and session update so the
        revoke logic exists in exactly one place.
        """
        revoked: list[str] = []
        agent = self.repo.agents.get(session.agent_id) if session.agent_id else None
        defaults = dict(agent.permissions) if agent else dict(DEFAULT_PERMISSIONS)
        for perm in _WORKSPACE_SCOPED_PERMISSIONS:
            if session.permissions.get(perm, False):
                self.repo.sessions.revoke_permission(session.id, perm)
                revoked.append(perm)
            session.permissions[perm] = bool(defaults.get(perm, False))
        return revoked

    def set_session_workspace(
        self,
        session_id: str,
        workspace_path: str | None,
        *,
        reason: str | None = None,
    ) -> Session:
        current = self.repo.sessions.get(session_id)
        if current is None:
            raise KeyError("会话不存在")
        if current.status in _BUSY_STATUSES:
            raise ValueError("会话繁忙，请等待当前任务结束后再切换工作目录")
        previous = current.workspace_path
        target = resolve_workspace(workspace_path)
        revoked: list[str] = []
        if previous != target:
            revoked = self.revoke_workspace_scoped_permissions(current)
        current.workspace_path = target
        updated = self.repo.sessions.update(current)
        self.event_bus.emit(
            "session_workspace_changed", session_id,
            workspace_path=target, previous=previous, revoked=revoked, reason=reason,
        )
        return updated

    def session_permission_grants(self, session_id: str) -> list[dict[str, Any]]:
        return self.repo.sessions.list_permissions(session_id)

    def authorize_session_permission(
        self,
        session_id: str,
        permission: str,
        *,
        reason: str | None = None,
    ) -> Session:
        current = self.repo.sessions.get(session_id)
        if current is None:
            raise KeyError("会话不存在")
        if permission not in DEFAULT_PERMISSIONS:
            raise ValueError(f"未知权限：{permission}")
        if permission in _WORKSPACE_SCOPED_PERMISSIONS and not current.workspace_path:
            raise ValueError("请先选择项目工作区")
        self.repo.sessions.grant_permission(session_id, permission, granted_by="user", reason=reason)
        perms = dict(current.permissions)
        perms[permission] = True
        current.permissions = perms
        updated = self.repo.sessions.update(current)
        self.event_bus.emit(
            "session_permission_granted", session_id, permission=permission, reason=reason,
        )
        return updated

    def revoke_session_permission(self, session_id: str, permission: str) -> Session:
        current = self.repo.sessions.get(session_id)
        if current is None:
            raise KeyError("会话不存在")
        self.repo.sessions.revoke_permission(session_id, permission)
        perms = dict(current.permissions)
        perms[permission] = False
        current.permissions = perms
        updated = self.repo.sessions.update(current)
        self.event_bus.emit("session_permission_revoked", session_id, permission=permission)
        return updated

    def archive_session(self, session_id: str) -> None:
        self.repo.sessions.set_archived(session_id, True)
        self.repo.subscriptions.disable_for_session(session_id)
        self.event_bus.emit("session_archived", session_id)

    def unarchive_session(self, session_id: str, *, restore_subscriptions: bool = False) -> None:
        self.repo.sessions.set_archived(session_id, False)
        if restore_subscriptions:
            self.repo.subscriptions.restore_for_session(session_id)
            self.event_bus.emit("subscription", session_id, status="watching")
        self.event_bus.emit("session_updated", session_id)

    # ---- agent profiles (configuration resources, never runtime) ---------
    def list_agents(self, *, include_archived: bool = False, search: str = "") -> list[AgentProfile]:
        return self.repo.agents.list(include_archived=include_archived, search=search)

    def get_agent(self, agent_id: str) -> AgentProfile | None:
        return self.repo.agents.get(agent_id)

    def create_agent(
        self,
        *,
        name: str,
        model_config_id: str,
        role: str = "worker",
        description: str = "",
        system_prompt: str = "",
        tool_policy: dict[str, Any] | None = None,
        permissions: dict[str, bool] | None = None,
        default_workspace: str | None = None,
        adapter_type: str = "pydantic_ai",
        memory_scope: str = "session",
        execution_mode: str = AGENT_MODE_AGENT,
        reviewer_slot: str = REVIEWER_SLOT_NONE,
    ) -> AgentProfile:
        mode, slot = _normalize_execution_mode(execution_mode, reviewer_slot)
        if adapter_type not in ("pydantic_ai", "codex", "web_playwright"):
            raise ValueError("可用路线：API Agent、Native Agent（Codex）、Web Agent")
        if mode == AGENT_MODE_CHAT_REVIEWER and adapter_type != "pydantic_ai":
            raise ValueError("纯 Chat 审核者只能使用 API Agent 路线")
        if adapter_type == "codex":
            # Native route owns its model; the profile row must say so instead
            # of borrowing whatever API model happened to be selected in the UI.
            model = self.models.ensure_codex_model()
        elif adapter_type == "web_playwright":
            model = self.models.ensure_web_model()
        else:
            model = self.repo.models.get(model_config_id)
            if model is None:
                raise KeyError("模型配置不存在")
            if self.models.is_route_placeholder(model):
                raise ValueError("Codex / Web 路线占位模型不能绑定 API Agent，请选择 API 模型")

        agent_id = new_id("agent")
        if mode == AGENT_MODE_CHAT_REVIEWER:
            violations = _chat_reviewer_request_violations(permissions)
            if violations:
                raise ValueError(f"纯 Chat 审核者不能开启权限：{', '.join(violations)}")
            workspace = None
            default_workspace = None
            perms = dict(CHAT_REVIEWER_PERMISSIONS)
            effective_tool_policy: dict[str, Any] = {}
        else:
            if default_workspace:
                # G03：提供的默认工作区必须存在且可用。
                workspace = validate_workspace(default_workspace)
            else:
                workspace = None
            if workspace is None:
                # G04：创建 Agent 同事务语义内自动分配独立默认工作区；目录失败则 Agent 不落库。
                workspace = ensure_default_workspace(agent_id)
                default_workspace = workspace
            perms = dict(DEFAULT_PERMISSIONS)
            if permissions:
                perms.update({k: bool(v) for k, v in permissions.items()})
            if not workspace and (perms.get("write") or perms.get("terminal")):
                raise ValueError("开启写入或终端权限前必须选择工作目录")
            effective_tool_policy = dict(tool_policy or {})

        if memory_scope not in ("session", "agent", "workspace", "collaboration"):
            raise ValueError("memory_scope 必须是 session/agent/workspace/collaboration")
        agent = AgentProfile(
            id=agent_id,
            name=name.strip() or "未命名 Agent",
            role=role.strip() or "worker",
            description=description.strip(),
            model_config_id=model.id,
            adapter_type=adapter_type,
            system_prompt=system_prompt,
            tool_policy=effective_tool_policy,
            permissions=perms,
            default_workspace=str(workspace) if workspace is not None else None,
            memory_scope=memory_scope,
            execution_mode=mode,
            reviewer_slot=slot,
        )
        self.repo.agents.create(agent)
        self.event_bus.emit("agent_created", None, agent=dataclasses.asdict(agent))
        return agent

    def update_agent(self, agent: AgentProfile) -> AgentProfile:
        if self.repo.agents.get(agent.id) is None:
            raise KeyError("Agent 不存在")
        mode, slot = _normalize_execution_mode(agent.execution_mode, agent.reviewer_slot)
        agent.execution_mode = mode
        agent.reviewer_slot = slot
        if mode == AGENT_MODE_CHAT_REVIEWER:
            if agent.adapter_type != "pydantic_ai":
                raise ValueError("纯 Chat 审核者只能使用 API Agent 路线")
            violations = _chat_reviewer_request_violations(agent.permissions)
            if violations:
                raise ValueError(f"纯 Chat 审核者不能开启权限：{', '.join(violations)}")
            agent.permissions = dict(CHAT_REVIEWER_PERMISSIONS)
            agent.tool_policy = {}
            agent.default_workspace = None
        if agent.adapter_type == "codex":
            agent.model_config_id = self.models.ensure_codex_model().id
        elif agent.adapter_type == "web_playwright":
            agent.model_config_id = self.models.ensure_web_model().id
        else:
            model = self.repo.models.get(agent.model_config_id)
            if model is None:
                raise KeyError("模型配置不存在")
            if self.models.is_route_placeholder(model):
                raise ValueError("Codex / Web 路线占位模型不能绑定 API Agent，请选择 API 模型")
        agent.default_workspace = resolve_workspace(agent.default_workspace)
        if not agent.default_workspace and (agent.permissions.get("write") or agent.permissions.get("terminal")):
            raise ValueError("开启写入或终端权限前必须选择工作目录")
        updated = self.repo.agents.update(agent)
        self.event_bus.emit("agent_updated", None, agent=dataclasses.asdict(updated))
        return updated

    def archive_agent(self, agent_id: str) -> None:
        self.repo.agents.set_archived(agent_id, True)
        self.event_bus.emit("agent_archived", None, agent_id=agent_id)

    def unarchive_agent(self, agent_id: str) -> None:
        self.repo.agents.set_archived(agent_id, False)
        self.event_bus.emit("agent_updated", None, agent_id=agent_id)

    def delete_agent(self, agent_id: str) -> None:
        self.repo.agents.delete(agent_id)
        self.event_bus.emit("agent_deleted", None, agent_id=agent_id)

    # ---- web accounts ---------------------------------------------------
    def list_web_accounts(self):
        from agent_workbench.adapters.web_profiles import WebAccountStore

        return WebAccountStore().list()

    def create_web_account(
        self,
        *,
        label: str,
        url: str,
        platform: str = "open-webui",
        user_data_dir: str | None = None,
    ):
        from agent_workbench.adapters.web_profiles import WebAccountStore

        return WebAccountStore().create(
            label=label, url=url, platform=platform, user_data_dir=user_data_dir
        )

    def delete_web_account(self, account_id: str) -> bool:
        from agent_workbench.adapters.web_profiles import WebAccountStore

        return WebAccountStore().delete(account_id)

    def web_account_busy(self, account_id: str) -> bool:
        from agent_workbench.adapters.web_agent import POOL

        return POOL.busy(account_id)

    # ---- chat -----------------------------------------------------------
    def open_question(self, session_id: str) -> dict[str, Any] | None:
        """单聊 `ask_user` 的待回复信号（scope=session，group_id 存会话 id）。"""
        return self.repo.groups.open_intent_signal(session_id, scope="session")

    def send_message(self, session_id: str, text: str,
                     canvas_refs: list[dict] | None = None) -> None:
        # 用户发来新消息即视为回答了单聊待回复提问：先收口 open 信号，
        # 否则前端会一直挂起「等待回复」横幅（群组/协作在 resume 时收口）。
        resolved = self.repo.groups.resolve_intent_signals(
            session_id, resolved_by="user", scope="session",
        )
        if resolved and self.event_bus is not None:
            self.event_bus.emit(
                "session_status", session_id, status="queued",
                resolved_question=True,
            )
        self.runtime.submit_user_message(session_id, text, canvas_refs=canvas_refs)

    def stop_session(self, session_id: str) -> bool:
        return self.runtime.stop_session(session_id)

    def messages(self, session_id: str):
        return self.repo.messages.list(session_id)

    def tool_calls(self, session_id: str):
        return self.repo.tool_calls.list_by_session(session_id)

    def execution_events(self, session_id: str | None = None, *, kind: str | None = None, limit: int = 200):
        return self.repo.execution_events.list(session_id=session_id, kind=kind, limit=limit)

    def pending_count(self, session_id: str) -> int:
        return self.runtime.pending_count(session_id)

    # ---- uncertain turn verification -------------------------------------
    def pending_turn_verifications(self) -> list[dict[str, Any]]:
        return self.repo.turns.list_turn_verifications("pending")

    def resolve_turn_verification(
        self, turn_id: str, status: str, *, note: str | None = None
    ) -> None:
        self.repo.turns.resolve_turn_verification(
            turn_id, status=status, resolved_by="user", note=note
        )
        self.event_bus.emit(
            "turn_verification", None, status=status, turn_id=turn_id, note=note,
        )
