from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from agent_workbench.domain.entities import (
    AgentGroup,
    AgentProfile,
    BudgetEvent,
    Collaboration,
    CollaborationEdge,
    Delivery,
    ExecutionEvent,
    ExternalEffect,
    GroupMember,
    GroupSession,
    Message,
    ModelConfig,
    RecoveryAction,
    Session,
    Task,
    ToolCall,
    Turn,
    utc_now,
)
from agent_workbench.storage.database import Database
from agent_workbench.storage.event_log import SessionEventRepository
from agent_workbench.storage.subscriptions import InboxRepository, SubscriptionRepository
from agent_workbench.utils.ids import new_id
from agent_workbench.utils.redact import redact_obj




def _grant(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"], "task_id": row["task_id"],
        "requested_budget": _loads(row["requested_budget"], {}),
        "approved_budget": _loads(row["approved_budget"], {}),
        "decision": row["decision"], "reason": row["reason"],
        "evidence_refs": _loads(row["evidence_refs"], []),
        "created_at": row["created_at"], "decided_at": row["decided_at"],
    }

def _loads(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _permission_grant_row(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    scope = _loads(data.pop("scope_json", None), None)
    data["scope"] = scope
    data["scope_json"] = scope
    data["legacy_broad_grant"] = bool(data.get("legacy_broad_grant"))
    return data


def _permission_request_row(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    scope = _loads(data.pop("scope_json", None), None)
    data["scope"] = scope
    data["scope_json"] = scope
    data["evidence"] = _loads(data.pop("evidence_json", None), {})
    return data


def _model(row: sqlite3.Row) -> ModelConfig:
    return ModelConfig(
        id=row["id"],
        display_name=row["display_name"],
        provider=row["provider"],
        base_url=row["base_url"],
        model_id=row["model_id"],
        credential_ref=row["credential_ref"],
        context_limit=int(row["context_limit"]),
        max_output=int(row["max_output"]),
        timeout_s=float(row["timeout_s"]),
        params=_loads(row["params_json"], {}),
        capabilities=_loads(row["capabilities_json"], {}),
        enabled=bool(row["enabled"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _agent(row: sqlite3.Row) -> AgentProfile:
    return AgentProfile(
        id=row["id"],
        name=row["name"],
        role=row["role"],
        description=row["description"],
        avatar=row["avatar"] if "avatar" in row.keys() else "",
        skill_ids=_loads(row["skill_ids_json"] if "skill_ids_json" in row.keys() else "[]", []),
        default_budget_policy=_loads(
            row["default_budget_policy_json"] if "default_budget_policy_json" in row.keys() else "{}", {},
        ),
        model_config_id=row["model_config_id"],
        adapter_type=row["adapter_type"],
        system_prompt=row["system_prompt"],
        tool_policy=_loads(row["tool_policy_json"], {}),
        permissions=_loads(row["permissions_json"], {}),
        default_workspace=row["default_workspace"],
        memory_scope=row["memory_scope"],
        execution_mode=row["execution_mode"] if "execution_mode" in row.keys() else "agent",
        reviewer_slot=row["reviewer_slot"] if "reviewer_slot" in row.keys() else "",
        enabled=bool(row["enabled"]),
        archived=bool(row["archived"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _session(row: sqlite3.Row) -> Session:
    keys = row.keys()
    return Session(
        id=row["id"],
        name=row["name"],
        model_config_id=row["model_config_id"],
        model_snapshot=_loads(row["model_snapshot_json"], {}),
        workspace_path=row["workspace_path"],
        context_kind=row["context_kind"] if "context_kind" in keys else "task",
        parent_group_session_id=(
            row["parent_group_session_id"] if "parent_group_session_id" in keys else None
        ),
        system_prompt=row["system_prompt"],
        permissions=_loads(row["permissions_json"], {}),
        memory_enabled=bool(row["memory_enabled"]),
        status=row["status"],
        connection_state=(
            row["connection_status"] if "connection_status" in keys
            else row["connection_state"] if "connection_state" in keys else "unknown"
        ),
        connection_detail=row["connection_detail"] if "connection_detail" in keys else None,
        last_connected_at=row["last_connected_at"] if "last_connected_at" in keys else None,
        archived=bool(row["archived"]),
        adapter_type=row["adapter_type"],
        agent_id=row["agent_id"] if "agent_id" in keys else None,
        agent_snapshot=_loads(row["agent_snapshot_json"], {}) if "agent_snapshot_json" in keys else {},
        session_overrides=_loads(row["session_overrides_json"], {}) if "session_overrides_json" in keys else {},
        tool_policy=_loads(row["tool_policy_json"], {}) if "tool_policy_json" in keys else {},
        memory_scope=row["memory_scope"] if "memory_scope" in keys else "session",
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _turn(row: sqlite3.Row) -> Turn:
    return Turn(
        id=row["id"],
        session_id=row["session_id"],
        seq=int(row["seq"]),
        trigger=row["trigger"],
        status=row["status"],
        collaboration_id=row["collaboration_id"],
        source_delivery_id=row["source_delivery_id"],
        task_id=row["task_id"] if "task_id" in row.keys() else None,
        subscription_id=row["subscription_id"] if "subscription_id" in row.keys() else None,
        inbox_event_id=row["inbox_event_id"] if "inbox_event_id" in row.keys() else None,
        chain_depth=int(row["chain_depth"]) if "chain_depth" in row.keys() else 0,
        trace_id=row["trace_id"] if "trace_id" in row.keys() else None,
        correlation_id=row["correlation_id"] if "correlation_id" in row.keys() else None,
        causation_id=row["causation_id"] if "causation_id" in row.keys() else None,
        root_turn_id=row["root_turn_id"] if "root_turn_id" in row.keys() else None,
        error=row["error"],
        usage=_loads(row["usage_json"], None),
        execution_context=(
            _loads(row["execution_context_json"], None)
            if "execution_context_json" in row.keys() else None
        ),
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        created_at=row["created_at"],
    )


def _message(row: sqlite3.Row) -> Message:
    return Message(
        id=row["id"],
        session_id=row["session_id"],
        turn_id=row["turn_id"],
        seq=int(row["seq"]),
        role=row["role"],
        kind=row["kind"],
        content=row["content"],
        metadata=_loads(row["metadata_json"], None),
        created_at=row["created_at"],
    )


def _tool_call(row: sqlite3.Row) -> ToolCall:
    return ToolCall(
        id=row["id"],
        session_id=row["session_id"],
        turn_id=row["turn_id"],
        call_id=row["call_id"],
        tool_name=row["tool_name"],
        args=_loads(row["args_json"], None),
        status=row["status"],
        task_id=row["task_id"] if "task_id" in row.keys() else None,
        stdout=row["stdout"],
        stderr=row["stderr"],
        exit_code=row["exit_code"],
        result_text=row["result_text"],
        error=row["error"],
        duration_ms=row["duration_ms"],
        attachment_path=row["attachment_path"],
        grant_id=row["grant_id"] if "grant_id" in row.keys() else None,
        grant_revoked_mid_turn=bool(
            row["grant_revoked_mid_turn"] if "grant_revoked_mid_turn" in row.keys() else 0
        ),
        created_at=row["created_at"],
        finished_at=row["finished_at"],
    )


def _collaboration(row: sqlite3.Row) -> Collaboration:
    return Collaboration(
        id=row["id"],
        mode=row["mode"],
        initiator_session_id=row["initiator_session_id"],
        partner_session_id=row["partner_session_id"],
        direction=row["direction"],
        status=row["status"],
        max_deliveries=int(row["max_deliveries"]),
        delivery_count=int(row["delivery_count"]),
        initial_task=row["initial_task"],
        stop_condition=row["stop_condition"],
        ended_reason=row["ended_reason"],
        task_id=row["task_id"] if "task_id" in row.keys() else None,
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _delivery(row: sqlite3.Row) -> Delivery:
    return Delivery(
        id=row["id"],
        collaboration_id=row["collaboration_id"],
        sender_session_id=row["sender_session_id"],
        recipient_session_id=row["recipient_session_id"],
        source_turn_id=row["source_turn_id"],
        causation_id=row["causation_id"],
        body=row["body"],
        status=row["status"],
        attempt_count=int(row["attempt_count"]),
        task_id=row["task_id"] if "task_id" in row.keys() else None,
        chain_depth=int(row["chain_depth"]) if "chain_depth" in row.keys() else 0,
        trace_id=row["trace_id"] if "trace_id" in row.keys() else None,
        correlation_id=row["correlation_id"] if "correlation_id" in row.keys() else None,
        created_at=row["created_at"],
        claimed_at=row["claimed_at"],
        completed_at=row["completed_at"],
        error=row["error"],
        message_id=row["message_id"] if "message_id" in row.keys() else None,
    )


def _task(row: sqlite3.Row) -> Task:
    keys = row.keys()
    return Task(
        id=row["id"], title=row["title"], goal=row["goal"], status=row["status"],
        owner_session_id=row["owner_session_id"],
        constraints=_loads(row["constraints_json"], {}),
        budget=_loads(row["budget_json"], {}),
        progress=_loads(row["progress_json"], {}),
        acceptance=_loads(row["acceptance_json"], {}),
        repo_root=row["repo_root"] if "repo_root" in keys else None,
        repo_required=bool(row["repo_required"]) if "repo_required" in keys else False,
        push_remote=(row["push_remote"] if "push_remote" in keys else None) or "origin",
        push_branch=row["push_branch"] if "push_branch" in keys else None,
        auto_push_on_pass=bool(row["auto_push_on_pass"]) if "auto_push_on_pass" in keys else False,
        auto_approve_agent_plan=bool(row["auto_approve_agent_plan"]) if "auto_approve_agent_plan" in keys else False,
        approval_policy=(row["approval_policy"] if "approval_policy" in keys else None) or "human_only",
        approver_session_id=(row["approver_session_id"] if "approver_session_id" in keys else None) or "",
        requires_human_approval=_loads(row["requires_human_approval"], []) if "requires_human_approval" in keys else [],
        created_at=row["created_at"], updated_at=row["updated_at"],
        started_at=row["started_at"], finished_at=row["finished_at"],
    )


def _recovery_action(row: sqlite3.Row) -> RecoveryAction:
    return RecoveryAction(
        id=row["id"], delivery_id=row["delivery_id"], action=row["action"],
        actor=row["actor"], note=row["note"], before_status=row["before_status"],
        after_status=row["after_status"], created_at=row["created_at"],
    )


def _external_effect(row: sqlite3.Row) -> ExternalEffect:
    keys = row.keys()
    return ExternalEffect(
        id=row["id"], idempotency_key=row["idempotency_key"],
        session_id=row["session_id"], tool_name=row["tool_name"], status=row["status"],
        delivery_id=row["delivery_id"], turn_id=row["turn_id"], task_id=row["task_id"],
        tool_call_id=row["tool_call_id"], args_hash=row["args_hash"],
        result_json=row["result_json"], error=row["error"],
        policy=row["policy"] if "policy" in keys else "unknown",
        idempotency_scope=row["idempotency_scope"] if "idempotency_scope" in keys else None,
        attempt_count=int(row["attempt_count"]) if "attempt_count" in keys else 1,
        created_at=row["created_at"], updated_at=row["updated_at"],
    )


class ModelConfigRepository:
    def __init__(self, db: Database):
        self.db = db

    def list(self, *, enabled_only: bool = False) -> list[ModelConfig]:
        sql = "SELECT * FROM model_configs"
        if enabled_only:
            sql += " WHERE enabled=1"
        sql += " ORDER BY updated_at DESC"
        return [_model(r) for r in self.db.query(sql)]

    def get(self, model_id: str) -> ModelConfig | None:
        row = self.db.query_one("SELECT * FROM model_configs WHERE id=?", (model_id,))
        return _model(row) if row else None

    def count(self) -> int:
        return int(self.db.scalar("SELECT COUNT(*) FROM model_configs") or 0)

    def create(self, config: ModelConfig) -> ModelConfig:
        now = utc_now()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO model_configs(
                    id, display_name, provider, base_url, model_id, credential_ref,
                    context_limit, max_output, timeout_s, params_json, capabilities_json,
                    enabled, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    config.id, config.display_name, config.provider, config.base_url,
                    config.model_id, config.credential_ref, config.context_limit,
                    config.max_output, config.timeout_s, _dumps(config.params),
                    _dumps(config.capabilities), int(config.enabled), now, now,
                ),
            )
        config.created_at = now
        config.updated_at = now
        return config

    def update(self, config: ModelConfig) -> ModelConfig:
        now = utc_now()
        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                UPDATE model_configs SET
                    display_name=?, provider=?, base_url=?, model_id=?, credential_ref=?,
                    context_limit=?, max_output=?, timeout_s=?, params_json=?,
                    capabilities_json=?, enabled=?, updated_at=?
                WHERE id=?
                """,
                (
                    config.display_name, config.provider, config.base_url, config.model_id,
                    config.credential_ref, config.context_limit, config.max_output,
                    config.timeout_s, _dumps(config.params), _dumps(config.capabilities),
                    int(config.enabled), now, config.id,
                ),
            )
            if cur.rowcount == 0:
                raise KeyError(f"model config not found: {config.id}")
        config.updated_at = now
        return config

    def delete(self, model_id: str) -> None:
        if self.references(model_id):
            raise ValueError("模型仍被会话引用，不能删除")
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM model_configs WHERE id=?", (model_id,))

    def references(self, model_id: str) -> int:
        return int(self.db.scalar("SELECT COUNT(*) FROM sessions WHERE model_config_id=?", (model_id,)) or 0)


class SecretRepository:
    def __init__(self, db: Database):
        self.db = db

    def put(self, secret_id: str, ciphertext: bytes) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO secrets(id, ciphertext, created_at) VALUES (?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET ciphertext=excluded.ciphertext, created_at=excluded.created_at",
                (secret_id, sqlite3.Binary(ciphertext), utc_now()),
            )

    def get(self, secret_id: str) -> bytes | None:
        row = self.db.query_one("SELECT ciphertext FROM secrets WHERE id=?", (secret_id,))
        return bytes(row["ciphertext"]) if row else None

    def delete(self, secret_id: str) -> None:
        self.db.execute("DELETE FROM secrets WHERE id=?", (secret_id,))


class AgentRepository:
    def __init__(self, db: Database):
        self.db = db

    def list(self, *, include_archived: bool = False, search: str = "") -> list[AgentProfile]:
        sql = "SELECT * FROM agents"
        clauses: list[str] = []
        params: list[Any] = []
        if not include_archived:
            clauses.append("archived=0")
        if search.strip():
            clauses.append("(name LIKE ? OR description LIKE ? OR system_prompt LIKE ?)")
            term = f"%{search.strip()}%"
            params.extend([term, term, term])
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY updated_at DESC"
        return [_agent(row) for row in self.db.query(sql, params)]

    def get(self, agent_id: str) -> AgentProfile | None:
        row = self.db.query_one("SELECT * FROM agents WHERE id=?", (agent_id,))
        return _agent(row) if row else None

    def create(self, agent: AgentProfile) -> AgentProfile:
        now = utc_now()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO agents(
                    id, name, role, description, model_config_id, adapter_type,
                    system_prompt, tool_policy_json, permissions_json, default_workspace,
                    memory_scope, execution_mode, reviewer_slot, enabled, archived, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    agent.id, agent.name, agent.role, agent.description,
                    agent.model_config_id, agent.adapter_type, agent.system_prompt,
                    _dumps(agent.tool_policy), _dumps(agent.permissions),
                    agent.default_workspace, agent.memory_scope,
                    agent.execution_mode, agent.reviewer_slot,
                    int(agent.enabled), int(agent.archived), now, now,
                ),
            )
        agent.created_at = now
        agent.updated_at = now
        return agent

    def update(self, agent: AgentProfile) -> AgentProfile:
        now = utc_now()
        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                UPDATE agents SET
                    name=?, role=?, description=?, model_config_id=?, adapter_type=?,
                    system_prompt=?, tool_policy_json=?, permissions_json=?,
                    default_workspace=?, memory_scope=?, execution_mode=?, reviewer_slot=?,
                    enabled=?, archived=?, updated_at=?
                WHERE id=?
                """,
                (
                    agent.name, agent.role, agent.description, agent.model_config_id,
                    agent.adapter_type, agent.system_prompt, _dumps(agent.tool_policy),
                    _dumps(agent.permissions), agent.default_workspace, agent.memory_scope,
                    agent.execution_mode, agent.reviewer_slot,
                    int(agent.enabled), int(agent.archived), now, agent.id,
                ),
            )
            if cur.rowcount == 0:
                raise KeyError(f"agent not found: {agent.id}")
        agent.updated_at = now
        return agent

    def set_archived(self, agent_id: str, archived: bool) -> None:
        self.db.execute(
            "UPDATE agents SET archived=?, updated_at=? WHERE id=?",
            (int(archived), utc_now(), agent_id),
        )

    def session_count(self, agent_id: str, *, include_archived: bool = True) -> int:
        sql = "SELECT COUNT(*) FROM sessions WHERE agent_id=?"
        if not include_archived:
            sql += " AND archived=0"
        return int(self.db.scalar(sql, (agent_id,)) or 0)

    def delete(self, agent_id: str) -> None:
        if self.session_count(agent_id):
            raise ValueError("该 Agent 仍有关联会话，不能删除；可先归档或迁移会话")
        self.db.execute("DELETE FROM agents WHERE id=?", (agent_id,))


class SessionRepository:
    def __init__(self, db: Database):
        self.db = db

    def list(self, *, include_archived: bool = False, search: str = "", agent_id: str | None = None) -> list[Session]:
        sql = "SELECT * FROM sessions"
        clauses: list[str] = []
        params: list[Any] = []
        if not include_archived:
            clauses.append("archived=0")
        if agent_id:
            clauses.append("agent_id=?")
            params.append(agent_id)
        if search.strip():
            clauses.append("(name LIKE ? OR system_prompt LIKE ?)")
            term = f"%{search.strip()}%"
            params.extend([term, term])
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY updated_at DESC"
        return [_session(r) for r in self.db.query(sql, params)]

    def get(self, session_id: str) -> Session | None:
        row = self.db.query_one("SELECT * FROM sessions WHERE id=?", (session_id,))
        return _session(row) if row else None

    def create(self, session: Session) -> Session:
        now = utc_now()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO sessions(
                    id, name, model_config_id, model_snapshot_json, workspace_path,
                    system_prompt, permissions_json, memory_enabled, status, archived,
                    adapter_type, agent_id, agent_snapshot_json, session_overrides_json,
                    tool_policy_json, memory_scope, connection_status, connection_detail,
                    last_connected_at, created_at, updated_at,
                    context_kind, parent_group_session_id
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    session.id, session.name, session.model_config_id,
                    _dumps(session.model_snapshot), session.workspace_path,
                    session.system_prompt, _dumps(session.permissions),
                    int(session.memory_enabled), session.status, int(session.archived),
                    session.adapter_type, session.agent_id, _dumps(session.agent_snapshot),
                    _dumps(session.session_overrides), _dumps(session.tool_policy),
                    session.memory_scope, session.connection_state, session.connection_detail,
                    session.last_connected_at, now, now,
                    session.context_kind, session.parent_group_session_id,
                ),
            )
        session.created_at = now
        session.updated_at = now
        return session

    def update(self, session: Session) -> Session:
        now = utc_now()
        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                UPDATE sessions SET
                    name=?, model_config_id=?, model_snapshot_json=?, workspace_path=?,
                    system_prompt=?, permissions_json=?, memory_enabled=?, status=?,
                    archived=?, adapter_type=?, agent_id=?, agent_snapshot_json=?,
                    session_overrides_json=?, tool_policy_json=?, memory_scope=?,
                    connection_status=?, connection_detail=?, last_connected_at=?,
                    updated_at=?
                WHERE id=?
                """,
                (
                    session.name, session.model_config_id, _dumps(session.model_snapshot),
                    session.workspace_path, session.system_prompt, _dumps(session.permissions),
                    int(session.memory_enabled), session.status, int(session.archived),
                    session.adapter_type, session.agent_id, _dumps(session.agent_snapshot),
                    _dumps(session.session_overrides), _dumps(session.tool_policy),
                    session.memory_scope, session.connection_state, session.connection_detail,
                    session.last_connected_at, now, session.id,
                ),
            )
            if cur.rowcount == 0:
                raise KeyError(f"session not found: {session.id}")
        session.updated_at = now
        return session

    def set_status(self, session_id: str, status: str) -> None:
        self.db.execute(
            "UPDATE sessions SET status=?, updated_at=? WHERE id=?",
            (status, utc_now(), session_id),
        )

    def set_connection_state(
        self, session_id: str, state: str, detail: str | None = None
    ) -> None:
        now = utc_now()
        connected = now if state == "connected" else None
        self.db.execute(
            "UPDATE sessions SET connection_status=?, connection_detail=?, "
            "last_connected_at=COALESCE(?, last_connected_at), updated_at=? WHERE id=?",
            (state, detail, connected, now, session_id),
        )

    def grant_permission(
        self, session_id: str, permission: str, *, granted_by: str, reason: str | None = None,
        expires_at: str | None = None,
    ) -> str:
        """Grant a full-workspace permission (legacy direct-human path). Returns grant id."""
        now = utc_now()
        row = self.db.query_one(
            "SELECT id FROM permission_grants WHERE session_id=? AND permission=? "
            "AND revoked_at IS NULL AND scope_json IS NULL ORDER BY granted_at DESC LIMIT 1",
            (session_id, permission),
        )
        if row is not None:
            grant_id = str(row["id"])
            self.db.execute(
                "UPDATE permission_grants SET granted_by=?, reason=?, granted_at=?, "
                "expires_at=?, revoked_at=NULL, legacy_broad_grant=0, risk_tier='high' "
                "WHERE id=?",
                (granted_by, reason, now, expires_at, grant_id),
            )
            return grant_id
        grant_id = new_id("perm")
        self.db.execute(
            "INSERT INTO permission_grants(id, session_id, permission, granted_by, reason, "
            "granted_at, expires_at, scope_json, risk_tier, legacy_broad_grant) "
            "VALUES (?,?,?,?,?,?,?,NULL,'high',0)",
            (grant_id, session_id, permission, granted_by, reason, now, expires_at),
        )
        return grant_id

    def revoke_permission(self, session_id: str, permission: str) -> None:
        self.db.execute(
            "UPDATE permission_grants SET revoked_at=? WHERE session_id=? AND permission=? "
            "AND revoked_at IS NULL",
            (utc_now(), session_id, permission),
        )

    def list_permissions(self, session_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT id, session_id, permission, granted_by, reason, granted_at, "
            "expires_at, revoked_at, scope_json, risk_tier, legacy_broad_grant, "
            "source_request_id, approver_session_id, grant_event_id "
            "FROM permission_grants WHERE session_id=? ORDER BY granted_at ASC",
            (session_id,),
        )
        return [_permission_grant_row(row) for row in rows]

    def set_archived(self, session_id: str, archived: bool) -> None:
        self.db.execute(
            "UPDATE sessions SET archived=?, updated_at=? WHERE id=?",
            (int(archived), utc_now(), session_id),
        )

    def delete(self, session_id: str) -> None:
        self.db.execute("DELETE FROM sessions WHERE id=?", (session_id,))


class PermissionRepository:
    """Phase 1a permission requests + scoped-ready grants."""

    def __init__(self, db: Database):
        self.db = db

    def create_request(
        self, *, requester_session_id: str, permission: str, reason: str,
        scope: Any = None, risk_tier: str = "high", evidence: dict[str, Any] | None = None,
        expires_at: str | None = None,
    ) -> dict[str, Any]:
        request_id = new_id("preq")
        now = utc_now()
        scope_json = _dumps(scope) if scope is not None else None
        self.db.execute(
            "INSERT INTO permission_requests(id, requester_session_id, permission, scope_json, "
            "risk_tier, reason, evidence_json, status, requested_at, expires_at) "
            "VALUES (?,?,?,?,?,?,?,'pending',?,?)",
            (request_id, requester_session_id, permission, scope_json, risk_tier,
             reason, _dumps(evidence or {}), now, expires_at),
        )
        return self.get_request(request_id) or {}

    def get_request(self, request_id: str) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM permission_requests WHERE id=?", (request_id,))
        return _permission_request_row(row) if row is not None else None

    def list_requests(self, statuses: list[str] | None = None) -> list[dict[str, Any]]:
        if statuses:
            marks = ",".join("?" for _ in statuses)
            rows = self.db.query(
                f"SELECT * FROM permission_requests WHERE status IN ({marks}) "
                "ORDER BY requested_at ASC",
                tuple(statuses),
            )
        else:
            rows = self.db.query(
                "SELECT * FROM permission_requests ORDER BY requested_at DESC",
            )
        return [_permission_request_row(r) for r in rows]

    def overdue_open_requests(self, now: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM permission_requests WHERE status IN ('pending','escalated') "
            "AND expires_at IS NOT NULL AND expires_at <= ? ORDER BY expires_at ASC",
            (now,),
        )
        return [_permission_request_row(r) for r in rows]

    def mark_request_expired(self, request_id: str, *, now: str) -> bool:
        return bool(self.db.execute_count(
            "UPDATE permission_requests SET status='expired', decided_at=?, "
            "decided_by='system', decision_reason='expired' "
            "WHERE id=? AND status IN ('pending','escalated')",
            (now, request_id),
        ))

    def mark_request_escalated(self, request_id: str, *, reason: str) -> bool:
        return bool(self.db.execute_count(
            "UPDATE permission_requests SET status='escalated', decision_reason=? "
            "WHERE id=? AND status='pending'",
            (reason, request_id),
        ))

    def mark_request_denied(
        self, request_id: str, *, decided_by: str, decided_by_session_id: str | None,
        reason: str, now: str,
    ) -> bool:
        return bool(self.db.execute_count(
            "UPDATE permission_requests SET status='denied', decided_at=?, decided_by=?, "
            "decided_by_session_id=?, decision_reason=? "
            "WHERE id=? AND status IN ('pending','escalated')",
            (now, decided_by, decided_by_session_id, reason, request_id),
        ))

    def mark_request_granted(
        self, request_id: str, *, grant_id: str, decided_by: str,
        decided_by_session_id: str | None, reason: str, now: str,
    ) -> bool:
        return bool(self.db.execute_count(
            "UPDATE permission_requests SET status='granted', decided_at=?, decided_by=?, "
            "decided_by_session_id=?, decision_reason=?, grant_id=? "
            "WHERE id=? AND status IN ('pending','escalated')",
            (now, decided_by, decided_by_session_id, reason, grant_id, request_id),
        ))

    def create_grant(
        self, *, session_id: str, permission: str, granted_by: str, reason: str | None = None,
        scope: Any = None, risk_tier: str = "high", legacy_broad_grant: bool = False,
        source_request_id: str | None = None, approver_session_id: str | None = None,
        expires_at: str | None = None,
    ) -> dict[str, Any]:
        grant_id = new_id("perm")
        now = utc_now()
        self.db.execute(
            "INSERT INTO permission_grants(id, session_id, permission, granted_by, reason, "
            "granted_at, expires_at, scope_json, risk_tier, legacy_broad_grant, "
            "source_request_id, approver_session_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (grant_id, session_id, permission, granted_by, reason, now, expires_at,
             _dumps(scope) if scope is not None else None, risk_tier,
             int(legacy_broad_grant), source_request_id, approver_session_id),
        )
        return self.get_grant(grant_id) or {}

    def get_grant(self, grant_id: str) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM permission_grants WHERE id=?", (grant_id,))
        return _permission_grant_row(row) if row is not None else None

    def set_grant_event(self, grant_id: str, event_id: str) -> None:
        self.db.execute(
            "UPDATE permission_grants SET grant_event_id=? WHERE id=?", (event_id, grant_id),
        )

    def approve_request_atomic(
        self, request_id: str, *, session_id: str, permission: str, granted_by: str,
        grant_reason: str | None, decided_by: str, decided_by_session_id: str | None,
        decision_reason: str, risk_tier: str, now: str, scope: Any = None,
    ) -> dict[str, Any] | None:
        """CAS request -> granted and INSERT grant in one transaction.

        Returns None if the CAS lost (no grant is written); an INSERT failure
        rolls back the request status update as well.
        """
        grant_id = new_id("perm")

        def _tx(conn):
            cur = conn.execute(
                "UPDATE permission_requests SET status='granted', decided_at=?, decided_by=?, "
                "decided_by_session_id=?, decision_reason=?, grant_id=? "
                "WHERE id=? AND status IN ('pending','escalated')",
                (now, decided_by, decided_by_session_id, decision_reason, grant_id, request_id),
            )
            if cur.rowcount != 1:
                return False
            conn.execute(
                "INSERT INTO permission_grants(id, session_id, permission, granted_by, reason, "
                "granted_at, expires_at, scope_json, risk_tier, legacy_broad_grant, "
                "source_request_id, approver_session_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (grant_id, session_id, permission, granted_by, grant_reason, now, None,
                 _dumps(scope) if scope is not None else None, risk_tier, 0, request_id,
                 decided_by_session_id),
            )
            return True

        if not self.db.run_transaction(_tx):
            return None
        return self.get_grant(grant_id)

    def revoke_grant(self, grant_id: str, *, now: str | None = None) -> bool:
        return bool(self.db.execute_count(
            "UPDATE permission_grants SET revoked_at=? WHERE id=? AND revoked_at IS NULL",
            (now or utc_now(), grant_id),
        ))

    def list_grants(self, session_id: str | None = None) -> list[dict[str, Any]]:
        if session_id:
            rows = self.db.query(
                "SELECT * FROM permission_grants WHERE session_id=? ORDER BY granted_at DESC",
                (session_id,),
            )
        else:
            rows = self.db.query(
                "SELECT * FROM permission_grants ORDER BY granted_at DESC",
            )
        return [_permission_grant_row(r) for r in rows]


class TurnRepository:
    def __init__(self, db: Database):
        self.db = db

    def create(
        self,
        *,
        turn_id: str,
        session_id: str,
        trigger: str,
        collaboration_id: str | None = None,
        source_delivery_id: str | None = None,
        task_id: str | None = None,
        subscription_id: str | None = None,
        inbox_event_id: str | None = None,
        chain_depth: int = 0,
        trace_id: str | None = None,
        correlation_id: str | None = None,
        causation_id: str | None = None,
        root_turn_id: str | None = None,
        status: str = "queued",
        _conn: sqlite3.Connection | None = None,
    ) -> Turn:
        if _conn is not None:
            return self._insert(
                _conn,
                turn_id=turn_id,
                session_id=session_id,
                trigger=trigger,
                collaboration_id=collaboration_id,
                source_delivery_id=source_delivery_id,
                task_id=task_id,
                subscription_id=subscription_id,
                inbox_event_id=inbox_event_id,
                chain_depth=chain_depth,
                trace_id=trace_id,
                correlation_id=correlation_id,
                causation_id=causation_id,
                root_turn_id=root_turn_id,
                status=status,
            )
        # A10：无外部连接时，整个插入事务交给写线程。
        return self.db.run_transaction(
            lambda conn: self._insert(
                conn,
                turn_id=turn_id,
                session_id=session_id,
                trigger=trigger,
                collaboration_id=collaboration_id,
                source_delivery_id=source_delivery_id,
                task_id=task_id,
                subscription_id=subscription_id,
                inbox_event_id=inbox_event_id,
                chain_depth=chain_depth,
                trace_id=trace_id,
                correlation_id=correlation_id,
                causation_id=causation_id,
                root_turn_id=root_turn_id,
                status=status,
            )
        )

    def _insert(
        self,
        conn: sqlite3.Connection,
        *,
        turn_id: str,
        session_id: str,
        trigger: str,
        collaboration_id: str | None,
        source_delivery_id: str | None,
        task_id: str | None,
        subscription_id: str | None,
        inbox_event_id: str | None,
        chain_depth: int,
        trace_id: str | None,
        correlation_id: str | None,
        causation_id: str | None,
        root_turn_id: str | None,
        status: str,
    ) -> Turn:
        row = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 AS next FROM turns WHERE session_id=?",
            (session_id,),
        ).fetchone()
        seq = int(row["next"])
        now = utc_now()
        conn.execute(
            """
            INSERT INTO turns(
                id, session_id, seq, trigger, collaboration_id, source_delivery_id,
                task_id, subscription_id, inbox_event_id, chain_depth, trace_id,
                correlation_id, causation_id, root_turn_id, status, created_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                turn_id, session_id, seq, trigger, collaboration_id, source_delivery_id,
                task_id, subscription_id, inbox_event_id, max(0, int(chain_depth)),
                trace_id, correlation_id, causation_id, root_turn_id, status, now,
            ),
        )
        return Turn(
            id=turn_id, session_id=session_id, seq=seq, trigger=trigger,
            collaboration_id=collaboration_id, source_delivery_id=source_delivery_id,
            task_id=task_id, subscription_id=subscription_id,
            inbox_event_id=inbox_event_id, chain_depth=max(0, int(chain_depth)),
            trace_id=trace_id, correlation_id=correlation_id,
            causation_id=causation_id, root_turn_id=root_turn_id,
            status=status, created_at=now,
        )

    def get(self, turn_id: str) -> Turn | None:
        row = self.db.query_one("SELECT * FROM turns WHERE id=?", (turn_id,))
        return _turn(row) if row else None

    def last_completed_speaker(self, collaboration_id: str) -> str | None:
        """协作里最后一棒成功完成的发言者（崩溃恢复用它定位"下一棒"）。

        不能按 `turns.seq` 排序：seq 是**会话内**序号，两人交替发言时天然并列，
        跨会话比较会退化成按插入顺序取，恢复几乎总是重跑先插入的成员。
        """
        row = self.db.query_one(
            "SELECT session_id FROM turns WHERE collaboration_id=? AND status=? "
            "ORDER BY COALESCE(finished_at, created_at) DESC, rowid DESC LIMIT 1",
            (collaboration_id, "completed"),
        )
        return row["session_id"] if row else None

    def last_completed(self, collaboration_id: str) -> Turn | None:
        """协作里最后一棒成功完成的轮次（恢复锚点，A02 用它取原始输入）。"""
        row = self.db.query_one(
            "SELECT * FROM turns WHERE collaboration_id=? AND status=? "
            "ORDER BY COALESCE(finished_at, created_at) DESC, rowid DESC LIMIT 1",
            (collaboration_id, "completed"),
        )
        return _turn(row) if row else None

    def list_by_session(self, session_id: str, limit: int = 100) -> list[Turn]:
        rows = self.db.query(
            "SELECT * FROM turns WHERE session_id=? ORDER BY seq DESC LIMIT ?",
            (session_id, limit),
        )
        return [_turn(r) for r in reversed(rows)]

    def set_running(self, turn_id: str) -> None:
        self.db.execute(
            "UPDATE turns SET status='running', started_at=?, error=NULL WHERE id=?",
            (utc_now(), turn_id),
        )

    def finish(self, turn_id: str, status: str, *, usage: dict[str, Any] | None = None, error: str | None = None) -> None:
        self.db.execute(
            "UPDATE turns SET status=?, usage_json=?, error=?, finished_at=? WHERE id=?",
            (status, _dumps(usage) if usage else None, error, utc_now(), turn_id),
        )

    def set_execution_context(self, turn_id: str, context: dict[str, Any]) -> None:
        """Persist the Runtime-derived identity/policy snapshot for a turn."""

        self.db.execute(
            "UPDATE turns SET execution_context_json=? WHERE id=?",
            (_dumps(context or {}), turn_id),
        )

    def mark_interrupted(self) -> int:
        """Mark in-flight turns as interrupted, never as model failures.

        A hard kill leaves the real execution outcome unknown; the UI must show
        this state and rely on recovery/delivery records instead of silently
        replaying the turn.
        """
        rows = self.db.query("SELECT id, session_id FROM turns WHERE status IN ('queued','running')")
        now = utc_now()
        for row in rows:
            self.db.execute(
                "UPDATE turns SET status='interrupted', error=?, finished_at=? WHERE id=?",
                ("应用上次退出时该轮次未完成，需人工确认", now, row["id"]),
            )
            self.db.execute(
                "INSERT OR IGNORE INTO turn_verifications("
                "id, turn_id, session_id, reason, evidence_json, status, created_at"
                ") VALUES (?,?,?,?,?,'pending',?)",
                (new_id("verify"), row["id"], row["session_id"], "crash_mid_turn", "{}", now),
            )
        return len(rows)

    def list_turn_verifications(self, status: str = "pending") -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM turn_verifications WHERE status=? ORDER BY created_at ASC",
            (status,),
        )
        return [dict(row) for row in rows]

    def resolve_turn_verification(
        self, turn_id: str, *, status: str, resolved_by: str = "user", note: str | None = None
    ) -> None:
        if status not in ("confirmed_done", "confirmed_not_done", "abandoned"):
            raise ValueError("核验状态必须是 confirmed_done/confirmed_not_done/abandoned")
        now = utc_now()
        row = self.db.query_one("SELECT * FROM turn_verifications WHERE turn_id=?", (turn_id,))
        if row is None:
            raise KeyError("Turn 核验记录不存在")
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE turn_verifications SET status=?, resolved_by=?, resolved_at=?, note=? "
                "WHERE turn_id=?",
                (status, resolved_by, now, note, turn_id),
            )
            turn_status = {
                "confirmed_done": "completed",
                "confirmed_not_done": "failed",
                "abandoned": "interrupted",
            }[status]
            conn.execute("UPDATE turns SET status=? WHERE id=?", (turn_status, turn_id))

    def mark_running_tools_uncertain(self, reason: str = "进程中断，工具执行结果未知") -> int:
        rows = self.db.query("SELECT id FROM tool_calls WHERE status='running'")
        now = utc_now()
        for row in rows:
            self.db.execute(
                "UPDATE tool_calls SET status='uncertain', error=?, finished_at=? WHERE id=?",
                (reason, now, row["id"]),
            )
        return len(rows)


class MessageRepository:
    def __init__(self, db: Database):
        self.db = db

    def add(
        self,
        *,
        message_id: str,
        session_id: str,
        turn_id: str | None,
        role: str,
        kind: str,
        content: str,
        metadata: dict[str, Any] | None = None,
    ) -> Message:
        def _write(conn):
            row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 AS next FROM messages WHERE session_id=?",
                (session_id,),
            ).fetchone()
            seq = int(row["next"])
            now = utc_now()
            conn.execute(
                """
                INSERT INTO messages(id, session_id, turn_id, seq, role, kind, content, metadata_json, created_at)
                VALUES (?,?,?,?,?,?,?,?,?)
                """,
                (message_id, session_id, turn_id, seq, role, kind, content, _dumps(metadata) if metadata else None, now),
            )
            return seq, now

        # A10：消息序号分配 + 插入是一个事务，整体交给写线程。
        seq, now = self.db.run_transaction(_write)
        return Message(
            id=message_id, session_id=session_id, turn_id=turn_id, seq=seq,
            role=role, kind=kind, content=content, metadata=metadata, created_at=now,
        )

    def list(self, session_id: str, limit: int = 2000) -> list[Message]:
        rows = self.db.query(
            "SELECT * FROM messages WHERE session_id=? ORDER BY seq ASC LIMIT ?",
            (session_id, limit),
        )
        return [_message(r) for r in rows]

    def last_seq(self, session_id: str) -> int:
        return int(self.db.scalar("SELECT COALESCE(MAX(seq),0) FROM messages WHERE session_id=?", (session_id,)) or 0)

    def get(self, message_id: str) -> Message | None:
        row = self.db.query_one("SELECT * FROM messages WHERE id=?", (message_id,))
        return _message(row) if row is not None else None

    def clear(self, session_id: str) -> None:
        self.db.execute("DELETE FROM messages WHERE session_id=?", (session_id,))


class ToolCallRepository:
    def __init__(self, db: Database):
        self.db = db

    def start(
        self,
        *,
        tool_call_id: str,
        session_id: str,
        turn_id: str | None,
        call_id: str,
        tool_name: str,
        args: dict[str, Any] | None,
        task_id: str | None = None,
    ) -> ToolCall:
        now = utc_now()

        def _write(conn) -> None:
            conn.execute(
                """
                INSERT INTO tool_calls(
                    id, session_id, turn_id, call_id, tool_name, args_json, task_id, status, created_at
                ) VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(session_id, call_id) DO UPDATE SET
                    tool_name=excluded.tool_name, args_json=excluded.args_json,
                    task_id=COALESCE(excluded.task_id, tool_calls.task_id)
                """,
                (tool_call_id, session_id, turn_id, call_id, tool_name,
                 _dumps(args) if args else None, task_id, "running", now),
            )

        # A10：整个事务在写线程执行，不占用事件循环。
        self.db.run_transaction(_write)
        row = self.db.query_one("SELECT * FROM tool_calls WHERE session_id=? AND call_id=?", (session_id, call_id))
        assert row is not None
        return _tool_call(row)

    def finish(
        self,
        *,
        session_id: str,
        call_id: str,
        status: str,
        stdout: str | None = None,
        stderr: str | None = None,
        exit_code: int | None = None,
        result_text: str | None = None,
        error: str | None = None,
        duration_ms: int | None = None,
        attachment_path: str | None = None,
    ) -> None:
        self.db.execute(
            """
            UPDATE tool_calls SET status=?, stdout=?, stderr=?, exit_code=?, result_text=?,
                error=?, duration_ms=?, attachment_path=?, finished_at=?
            WHERE session_id=? AND call_id=?
            """,
            (status, stdout, stderr, exit_code, result_text, error, duration_ms,
             attachment_path, utc_now(), session_id, call_id),
        )

    def record_grant_audit(
        self, *, session_id: str, call_id: str, grant_id: str | None,
        grant_revoked_mid_turn: bool = False,
    ) -> None:
        self.db.execute(
            "UPDATE tool_calls SET grant_id=?, grant_revoked_mid_turn=? "
            "WHERE session_id=? AND call_id=?",
            (grant_id, int(bool(grant_revoked_mid_turn)), session_id, call_id),
        )

    def list_by_turn(self, turn_id: str) -> list[ToolCall]:
        rows = self.db.query("SELECT * FROM tool_calls WHERE turn_id=? ORDER BY created_at ASC", (turn_id,))
        return [_tool_call(r) for r in rows]

    def list_by_session(self, session_id: str, limit: int = 500) -> list[ToolCall]:
        rows = self.db.query(
            "SELECT * FROM tool_calls WHERE session_id=? ORDER BY created_at DESC LIMIT ?",
            (session_id, limit),
        )
        return [_tool_call(r) for r in reversed(rows)]

    def list_by_task(self, task_id: str, limit: int = 500) -> list[ToolCall]:
        rows = self.db.query(
            "SELECT * FROM tool_calls WHERE task_id=? ORDER BY created_at DESC LIMIT ?",
            (task_id, max(1, int(limit))),
        )
        return [_tool_call(r) for r in reversed(rows)]

    def mark_running_as_cancelled(self, session_id: str) -> None:
        self.db.execute(
            "UPDATE tool_calls SET status='cancelled', finished_at=? WHERE session_id=? AND status='running'",
            (utc_now(), session_id),
        )


class CollaborationRepository:
    def __init__(self, db: Database):
        self.db = db

    def create(self, collab: Collaboration) -> Collaboration:
        now = utc_now()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO collaborations(
                    id, mode, initiator_session_id, partner_session_id, direction, status,
                    max_deliveries, delivery_count, initial_task, stop_condition, ended_reason,
                    task_id, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    collab.id, collab.mode, collab.initiator_session_id, collab.partner_session_id,
                    collab.direction, collab.status, collab.max_deliveries, collab.delivery_count,
                    collab.initial_task, collab.stop_condition, collab.ended_reason,
                    collab.task_id, now, now,
                ),
            )
        collab.created_at = now
        collab.updated_at = now
        return collab

    def get(self, collaboration_id: str) -> Collaboration | None:
        row = self.db.query_one("SELECT * FROM collaborations WHERE id=?", (collaboration_id,))
        return _collaboration(row) if row else None

    def list(self, *, statuses: Iterable[str] | None = None, session_id: str | None = None) -> list[Collaboration]:
        sql = "SELECT * FROM collaborations"
        clauses: list[str] = []
        params: list[Any] = []
        if statuses:
            placeholders = ",".join("?" for _ in statuses)
            clauses.append(f"status IN ({placeholders})")
            params.extend(list(statuses))
        if session_id:
            clauses.append(
                "id IN (SELECT collaboration_id FROM collaboration_members WHERE session_id=?)"
            )
            params.append(session_id)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at DESC"
        return [_collaboration(r) for r in self.db.query(sql, params)]

    def active_for_session(self, session_id: str) -> Collaboration | None:
        row = self.db.query_one(
            "SELECT c.* FROM collaborations c "
            "JOIN collaboration_members m ON m.collaboration_id=c.id "
            "WHERE c.status IN ('running','paused') AND m.session_id=? "
            "ORDER BY c.created_at DESC LIMIT 1",
            (session_id,),
        )
        return _collaboration(row) if row else None

    def active_for_session_all(self, session_id: str) -> list[Collaboration]:
        rows = self.db.query(
            "SELECT c.* FROM collaborations c "
            "JOIN collaboration_members m ON m.collaboration_id=c.id "
            "WHERE c.status IN ('running','paused') AND m.session_id=? "
            "ORDER BY c.created_at ASC",
            (session_id,),
        )
        return [_collaboration(row) for row in rows]

    def by_task(self, task_id: str) -> list[Collaboration]:
        rows = self.db.query("SELECT * FROM collaborations WHERE task_id=? ORDER BY created_at", (task_id,))
        return [_collaboration(r) for r in rows]

    def add_member(self, collaboration_id: str, session_id: str, role: str = "member") -> None:
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO collaboration_members(collaboration_id, session_id, role, created_at) "
                "VALUES (?,?,?,?)",
                (collaboration_id, session_id, role, utc_now()),
            )

    def members(self, collaboration_id: str) -> list[str]:
        rows = self.db.query(
            "SELECT session_id FROM collaboration_members WHERE collaboration_id=? ORDER BY created_at ASC",
            (collaboration_id,),
        )
        return [r["session_id"] for r in rows]

    def update_status(self, collaboration_id: str, status: str, *, reason: str | None = None) -> None:
        self.db.execute(
            "UPDATE collaborations SET status=?, ended_reason=COALESCE(?, ended_reason), updated_at=? WHERE id=?",
            (status, reason, utc_now(), collaboration_id),
        )

    def increment_delivery(self, collaboration_id: str) -> int:
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE collaborations SET delivery_count=delivery_count+1, updated_at=? WHERE id=?",
                (utc_now(), collaboration_id),
            )
            row = conn.execute(
                "SELECT delivery_count FROM collaborations WHERE id=?", (collaboration_id,)
            ).fetchone()
            return int(row["delivery_count"]) if row else 0


class CollaborationEdgeRepository:
    def __init__(self, db: Database):
        self.db = db

    def add(self, collaboration_id: str, source_session_id: str, target_session_id: str, forward_mode: str = "full") -> None:
        if source_session_id == target_session_id:
            return
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO collaboration_edges("
                "id, collaboration_id, source_session_id, target_session_id, forward_mode, created_at"
                ") VALUES (?,?,?,?,?,?)",
                (new_id("edge"),
                 collaboration_id, source_session_id, target_session_id, forward_mode, utc_now()),
            )

    def list(self, collaboration_id: str) -> list[CollaborationEdge]:
        rows = self.db.query(
            "SELECT * FROM collaboration_edges WHERE collaboration_id=? ORDER BY created_at ASC",
            (collaboration_id,),
        )
        return [
            CollaborationEdge(
                id=r["id"], collaboration_id=r["collaboration_id"],
                source_session_id=r["source_session_id"], target_session_id=r["target_session_id"],
                forward_mode=r["forward_mode"], created_at=r["created_at"],
            )
            for r in rows
        ]

    def targets(self, collaboration_id: str, source_session_id: str) -> list[str]:
        rows = self.db.query(
            "SELECT target_session_id FROM collaboration_edges "
            "WHERE collaboration_id=? AND source_session_id=? ORDER BY created_at ASC",
            (collaboration_id, source_session_id),
        )
        return [r["target_session_id"] for r in rows]

    def clear(self, collaboration_id: str) -> None:
        self.db.execute("DELETE FROM collaboration_edges WHERE collaboration_id=?", (collaboration_id,))


class DeliveryRepository:
    def __init__(self, db: Database):
        self.db = db

    def enqueue(
        self,
        *,
        delivery_id: str,
        collaboration_id: str,
        sender_session_id: str,
        recipient_session_id: str,
        source_turn_id: str | None,
        causation_id: str | None,
        body: str,
        task_id: str | None = None,
        chain_depth: int = 0,
        trace_id: str | None = None,
        correlation_id: str | None = None,
        message_id: str | None = None,
    ) -> Delivery | None:
        """Insert a delivery. Returns None when the unique key already exists."""
        now = utc_now()
        try:
            with self.db.transaction() as conn:
                conn.execute(
                    """
                    INSERT INTO deliveries(
                        id, collaboration_id, sender_session_id, recipient_session_id,
                        source_turn_id, causation_id, body, task_id, chain_depth,
                        trace_id, correlation_id, status, attempt_count, created_at, message_id
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0,?,?)
                    """,
                    (delivery_id, collaboration_id, sender_session_id, recipient_session_id,
                     source_turn_id, causation_id, body, task_id, max(0, int(chain_depth)),
                     trace_id, correlation_id, "queued", now, message_id),
                )
        except sqlite3.IntegrityError:
            return None
        row = self.db.query_one("SELECT * FROM deliveries WHERE id=?", (delivery_id,))
        return _delivery(row) if row else None

    def enqueue_checked(
        self,
        *,
        delivery_id: str,
        collaboration_id: str,
        sender_session_id: str,
        recipient_session_id: str,
        source_turn_id: str | None,
        causation_id: str | None,
        body: str,
        task_id: str | None = None,
        chain_depth: int = 0,
        trace_id: str | None = None,
        correlation_id: str | None = None,
        message_id: str | None = None,
    ) -> tuple[Delivery | None, str]:
        """Atomically enforce collaboration state/budget, then insert with dedupe.

        Returns (delivery, reason). delivery is None when the collaboration is not
        running, the budget is exhausted, or the unique key already exists.
        """
        now = utc_now()
        with self.db.transaction() as conn:
            collab = conn.execute(
                "SELECT status, delivery_count, max_deliveries FROM collaborations WHERE id=?",
                (collaboration_id,),
            ).fetchone()
            if collab is None:
                return None, "协作不存在"
            if collab["status"] != "running":
                return None, f"协作状态为 {collab['status']}，不能继续投递"
            # P0 修复：只有系统派生投递（source_turn_id 非空）才参与去重。
            # 用户消息的 source_turn_id 恒为 NULL，SQLite 里 `NULL IS NULL` 为真，
            # 旧逻辑会把“同一发送者→同一接收者”的第二条用户消息误判为重复。
            if source_turn_id is not None:
                duplicate = conn.execute(
                    "SELECT id FROM deliveries WHERE collaboration_id=? AND source_turn_id=? "
                    "AND recipient_session_id=?",
                    (collaboration_id, source_turn_id, recipient_session_id),
                ).fetchone()
                if duplicate is not None:
                    return None, "重复投递已忽略"
            if int(collab["delivery_count"]) >= int(collab["max_deliveries"]):
                conn.execute(
                    "UPDATE collaborations SET status='ended', ended_reason=?, updated_at=? WHERE id=?",
                    ("达到最大投递轮数", now, collaboration_id),
                )
                return None, "达到最大投递轮数"
            try:
                conn.execute(
                    """
                    INSERT INTO deliveries(
                        id, collaboration_id, sender_session_id, recipient_session_id,
                        source_turn_id, causation_id, body, task_id, chain_depth,
                        trace_id, correlation_id, status, attempt_count, created_at, message_id
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0,?,?)
                    """,
                    (delivery_id, collaboration_id, sender_session_id, recipient_session_id,
                     source_turn_id, causation_id, body, task_id, max(0, int(chain_depth)),
                     trace_id, correlation_id, "queued", now, message_id),
                )
            except sqlite3.IntegrityError:
                return None, "重复投递已忽略"
            conn.execute(
                "UPDATE collaborations SET delivery_count=delivery_count+1, updated_at=? WHERE id=?",
                (now, collaboration_id),
            )
            row = conn.execute("SELECT * FROM deliveries WHERE id=?", (delivery_id,)).fetchone()
        return (_delivery(row) if row else None), "ok"

    def get(self, delivery_id: str) -> Delivery | None:
        """按 id 读取投递：接力推进需要读 causation_id 判断"@ 临时插入"。"""
        row = self.db.query_one("SELECT * FROM deliveries WHERE id=?", (delivery_id,))
        return _delivery(row) if row else None

    def claim_next(self, recipient_session_id: str) -> Delivery | None:
        now = utc_now()
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT id FROM deliveries WHERE recipient_session_id=? AND status='queued' "
                "ORDER BY created_at ASC LIMIT 1",
                (recipient_session_id,),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE deliveries SET status='claimed', attempt_count=attempt_count+1, claimed_at=? WHERE id=?",
                (now, row["id"]),
            )
            claimed = conn.execute("SELECT * FROM deliveries WHERE id=?", (row["id"],)).fetchone()
        return _delivery(claimed) if claimed else None

    def mark_running(self, delivery_id: str) -> None:
        self.db.execute(
            "UPDATE deliveries SET status='running' WHERE id=? AND status IN ('queued','claimed')",
            (delivery_id,),
        )

    @staticmethod
    def _attempt_clause(expected_attempt: int | None) -> tuple[str, tuple[Any, ...]]:
        if expected_attempt is None:
            return "", ()
        return " AND attempt_count=?", (int(expected_attempt),)

    def mark_completed(
        self, delivery_id: str, *, expected_attempt: int | None = None
    ) -> bool:
        # 终态不可被覆盖：已 completed / cancelled 的投递不再改写；attempt 条件用于
        # 阻止超时/重启后旧执行实例晚到的完成回执覆盖新一轮 claim。
        attempt_sql, attempt_params = self._attempt_clause(expected_attempt)
        affected = self.db.execute_count(
            "UPDATE deliveries SET status='completed', completed_at=?, error=NULL "
            "WHERE id=? AND status IN ('queued','claimed','running')" + attempt_sql,
            (utc_now(), delivery_id, *attempt_params),
        )
        return affected == 1

    def mark_failed(
        self,
        delivery_id: str,
        error: str,
        *,
        expected_attempt: int | None = None,
    ) -> bool:
        attempt_sql, attempt_params = self._attempt_clause(expected_attempt)
        affected = self.db.execute_count(
            "UPDATE deliveries SET status='failed', completed_at=?, error=? "
            "WHERE id=? AND status IN ('queued','claimed','running','uncertain')"
            + attempt_sql,
            (utc_now(), error, delivery_id, *attempt_params),
        )
        return affected == 1

    def mark_uncertain(
        self,
        delivery_id: str,
        error: str,
        *,
        expected_attempt: int | None = None,
    ) -> bool:
        attempt_sql, attempt_params = self._attempt_clause(expected_attempt)
        affected = self.db.execute_count(
            "UPDATE deliveries SET status='uncertain', completed_at=?, error=? "
            "WHERE id=? AND status IN ('queued','claimed','running')" + attempt_sql,
            (utc_now(), error, delivery_id, *attempt_params),
        )
        return affected == 1

    def requeue(
        self,
        delivery_id: str,
        note: str | None = None,
        *,
        expected_attempt: int | None = None,
    ) -> bool:
        """Return a claimed/running delivery to the durable queue.

        Used for budget pauses and other pre-execution blocks. This is not a
        recovery action: the delivery never started a model turn.
        """
        attempt_sql, attempt_params = self._attempt_clause(expected_attempt)
        with self.db.transaction() as conn:
            row = conn.execute("SELECT status FROM deliveries WHERE id=?", (delivery_id,)).fetchone()
            if row is None or row["status"] not in ("claimed", "running"):
                return False
            cursor = conn.execute(
                "UPDATE deliveries SET status='queued', claimed_at=NULL, completed_at=NULL, error=? "
                "WHERE id=? AND status IN ('claimed','running')" + attempt_sql,
                (note, delivery_id, *attempt_params),
            )
            if int(getattr(cursor, "rowcount", 0) or 0) != 1:
                return False
        return True

    def list_by_task(self, task_id: str, limit: int = 500) -> list[Delivery]:
        rows = self.db.query(
            "SELECT * FROM deliveries WHERE task_id=? ORDER BY created_at DESC LIMIT ?",
            (task_id, max(1, int(limit))),
        )
        return [_delivery(r) for r in rows]

    def pending_count(self, recipient_session_id: str) -> int:
        return int(self.db.scalar(
            "SELECT COUNT(*) FROM deliveries WHERE recipient_session_id=? AND status IN ('queued','claimed','running')",
            (recipient_session_id,),
        ) or 0)

    def status_counts(self) -> dict[str, int]:
        """按状态统计全部投递（P0-2 投递积压指标：queued/claimed/running）。"""
        rows = self.db.query("SELECT status, COUNT(*) AS n FROM deliveries GROUP BY status")
        return {str(row["status"]): int(row["n"]) for row in rows}

    def list_pending(self, recipient_session_id: str | None = None) -> list[Delivery]:
        if recipient_session_id:
            rows = self.db.query(
                "SELECT * FROM deliveries WHERE recipient_session_id=? AND status IN ('queued','claimed','running') "
                "ORDER BY created_at ASC",
                (recipient_session_id,),
            )
        else:
            rows = self.db.query(
                "SELECT * FROM deliveries WHERE status IN ('queued','claimed','running') ORDER BY created_at ASC"
            )
        return [_delivery(r) for r in rows]

    def recover_startup(self) -> int:
        """Claimed/running deliveries may have executed external actions; never auto-replay."""
        rows = self.db.query("SELECT id FROM deliveries WHERE status IN ('claimed','running')")
        for row in rows:
            self.db.execute(
                "UPDATE deliveries SET status='uncertain', error=?, completed_at=? WHERE id=?",
                ("应用重启时投递正在执行，外部操作结果未知，未自动重放", utc_now(), row["id"]),
            )
        return len(rows)

    def get(self, delivery_id: str) -> Delivery | None:
        row = self.db.query_one("SELECT * FROM deliveries WHERE id=?", (delivery_id,))
        return _delivery(row) if row else None

    def exists_causation(self, collaboration_id: str, causation_id: str) -> bool:
        """同一 causation 的投递是否已存在（重启恢复的幂等键）。"""
        row = self.db.query_one(
            "SELECT 1 FROM deliveries WHERE collaboration_id=? AND causation_id=? LIMIT 1",
            (collaboration_id, causation_id),
        )
        return row is not None

    def list_for_message(self, message_id: str) -> list[Delivery]:
        rows = self.db.query(
            "SELECT * FROM deliveries WHERE message_id=? ORDER BY created_at ASC",
            (message_id,),
        )
        return [_delivery(r) for r in rows]

    def cancel_for_recipient_sessions(self, session_ids: list[str], reason: str) -> int:
        """成员被移除时取消其尚未执行的投递（只动 queued，不打断已开始执行）。"""
        return len(self.cancel_pending_for_recipients(session_ids, reason))

    def cancel_pending_for_recipients(
        self, session_ids: list[str], reason: str
    ) -> list[dict[str, Any]]:
        """同 :meth:`cancel_for_recipient_sessions`，但返回被取消的投递（含 message_id）。

        事件层需要 ``message_id`` 才能让前端把消息标成取消；先查后改在同一事务里，
        避免先 UPDATE 再按条件反查导致漏行/多行。
        """
        ids = [sid for sid in dict.fromkeys(session_ids) if sid]
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        with self.db.transaction() as conn:
            rows = conn.execute(
                f"SELECT id, message_id FROM deliveries "
                f"WHERE status='queued' AND recipient_session_id IN ({placeholders})",
                tuple(ids),
            ).fetchall()
            if not rows:
                return []
            conn.execute(
                f"UPDATE deliveries SET status='cancelled', error=?, completed_at=? "
                f"WHERE status='queued' AND recipient_session_id IN ({placeholders})",
                (reason, utc_now(), *ids),
            )
            return [
                {"delivery_id": row["id"], "message_id": row["message_id"]} for row in rows
            ]

    def retry_failed(self, delivery_id: str) -> bool:
        """失败/不确定的投递回到队列；已完成或已取消的不允许重试。"""
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT status FROM deliveries WHERE id=?", (delivery_id,)
            ).fetchone()
            if row is None or row["status"] not in ("failed", "uncertain"):
                return False
            conn.execute(
                "UPDATE deliveries SET status='queued', claimed_at=NULL, completed_at=NULL, "
                "error=NULL WHERE id=?",
                (delivery_id,),
            )
        return True

    def cancel_for_collaboration(self, collaboration_id: str, reason: str) -> int:
        rows = self.db.query(
            "SELECT id FROM deliveries WHERE collaboration_id=? AND status IN ('queued','claimed')",
            (collaboration_id,),
        )
        for row in rows:
            self.db.execute(
                "UPDATE deliveries SET status='failed', completed_at=?, error=? WHERE id=?",
                (utc_now(), reason, row["id"]),
            )
        return len(rows)


class TaskRepository:
    def __init__(self, db: Database):
        self.db = db

    def create(self, task: Task, session_ids: list[str] | None = None) -> Task:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO tasks(
                    id, title, goal, status, owner_session_id, constraints_json,
                    budget_json, progress_json, acceptance_json, created_at, updated_at,
                    started_at, finished_at, repo_root, repo_required, push_remote, push_branch,
                    auto_push_on_pass, auto_approve_agent_plan,
                    approval_policy, approver_session_id, requires_human_approval
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    task.id, task.title, task.goal, task.status, task.owner_session_id,
                    _dumps(task.constraints), _dumps(task.budget), _dumps(task.progress),
                    _dumps(task.acceptance), task.created_at, task.updated_at,
                    task.started_at, task.finished_at,
                    task.repo_root, 1 if task.repo_required else 0,
                    task.push_remote or "origin", task.push_branch,
                    1 if task.auto_push_on_pass else 0,
                    1 if task.auto_approve_agent_plan else 0,
                    task.approval_policy or "human_only",
                    task.approver_session_id or "",
                    _dumps(task.requires_human_approval or []),
                ),
            )
            for session_id in dict.fromkeys(session_ids or []):
                conn.execute(
                    """
                    INSERT OR IGNORE INTO task_sessions(task_id, session_id, role, created_at)
                    VALUES (?,?,?,?)
                    """,
                    (task.id, session_id, "owner" if session_id == task.owner_session_id else "member", task.created_at),
                )
        return task

    def get(self, task_id: str) -> Task | None:
        row = self.db.query_one("SELECT * FROM tasks WHERE id=?", (task_id,))
        return _task(row) if row else None

    def set_repo_mapping(
        self,
        task_id: str,
        *,
        repo_root: str | None,
        repo_required: bool,
        push_remote: str = "origin",
        push_branch: str | None = None,
        auto_push_on_pass: bool = False,
    ) -> Task | None:
        self.db.execute(
            """UPDATE tasks SET repo_root=?, repo_required=?, push_remote=?, push_branch=?,
               auto_push_on_pass=?, updated_at=? WHERE id=?""",
            (repo_root, 1 if repo_required else 0, push_remote or "origin", push_branch,
             1 if auto_push_on_pass else 0, utc_now(), task_id),
        )
        return self.get(task_id)

    def set_auto_approve_agent_plan(self, task_id: str, enabled: bool) -> Task | None:
        self.db.execute(
            "UPDATE tasks SET auto_approve_agent_plan=?, approval_policy=?, updated_at=? WHERE id=?",
            (1 if enabled else 0, "auto" if enabled else "human_only", utc_now(), task_id),
        )
        return self.get(task_id)

    def set_plan_approval_policy(
        self,
        task_id: str,
        *,
        approval_policy: str,
        approver_session_id: str = "",
        requires_human_approval: list[str] | None = None,
    ) -> Task | None:
        self.db.execute(
            """
            UPDATE tasks
            SET approval_policy=?, approver_session_id=?, requires_human_approval=?,
                auto_approve_agent_plan=?, updated_at=?
            WHERE id=?
            """,
            (
                approval_policy,
                approver_session_id or "",
                _dumps(list(requires_human_approval or [])),
                1 if approval_policy == "auto" else 0,
                utc_now(),
                task_id,
            ),
        )
        return self.get(task_id)

    def add_session(self, task_id: str, session_id: str, role: str = "member") -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO task_sessions(task_id, session_id, role, created_at) VALUES (?,?,?,?)",
            (task_id, session_id, role, utc_now()),
        )

    def sessions(self, task_id: str) -> list[str]:
        rows = self.db.query(
            "SELECT session_id FROM task_sessions WHERE task_id=? ORDER BY created_at", (task_id,)
        )
        return [str(r["session_id"]) for r in rows]

    def list(self, *, status: str | None = None, session_id: str | None = None, limit: int = 100) -> list[Task]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("t.status=?")
            params.append(status)
        if session_id:
            clauses.append("EXISTS(SELECT 1 FROM task_sessions ts WHERE ts.task_id=t.id AND ts.session_id=?)")
            params.append(session_id)
        sql = "SELECT t.* FROM tasks t"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY t.updated_at DESC LIMIT ?"
        params.append(max(1, int(limit)))
        return [_task(r) for r in self.db.query(sql, params)]

    def set_status(
        self,
        task_id: str,
        status: str,
        *,
        progress: dict[str, Any] | None = None,
        acceptance: dict[str, Any] | None = None,
        finished: bool = False,
    ) -> Task | None:
        now = utc_now()
        with self.db.transaction() as conn:
            current = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if current is None:
                return None
            started_at = current["started_at"]
            if started_at is None and status in ("running", "paused", "completed", "failed", "cancelled"):
                started_at = now
            finished_at = now if finished else current["finished_at"]
            conn.execute(
                """
                UPDATE tasks SET status=?, progress_json=?, acceptance_json=?,
                    started_at=?, finished_at=?, updated_at=? WHERE id=?
                """,
                (
                    status,
                    _dumps(progress if progress is not None else _loads(current["progress_json"], {})),
                    _dumps(acceptance if acceptance is not None else _loads(current["acceptance_json"], {})),
                    started_at, finished_at, now, task_id,
                ),
            )
            row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        return _task(row) if row else None

    def update_progress(self, task_id: str, progress: dict[str, Any]) -> None:
        self.db.execute(
            "UPDATE tasks SET progress_json=?, updated_at=? WHERE id=?",
            (_dumps(progress), utc_now(), task_id),
        )

    def update_budget(self, task_id: str, budget: dict[str, Any]) -> None:
        self.db.execute(
            "UPDATE tasks SET budget_json=?, updated_at=? WHERE id=?",
            (_dumps(budget), utc_now(), task_id),
        )

    def usage(self, task_id: str) -> dict[str, int]:
        """Aggregate real turn/tool usage for one Task.

        `requests` is the model-request count reported by the adapter, not the
        number of turns; one turn may contain several model requests.
        """
        row = self.db.query_one(
            """
            SELECT
                COUNT(*) AS turn_count,
                COALESCE(SUM(CASE WHEN json_valid(usage_json)
                    THEN COALESCE(json_extract(usage_json, '$.input_tokens'), 0)
                       + COALESCE(json_extract(usage_json, '$.output_tokens'), 0)
                    ELSE 0 END), 0) AS total_tokens,
                COALESCE(SUM(CASE WHEN json_valid(usage_json)
                    THEN COALESCE(json_extract(usage_json, '$.requests'), 0)
                    ELSE 0 END), 0) AS model_calls,
                COALESCE(SUM(CASE WHEN json_valid(usage_json)
                    THEN COALESCE(json_extract(usage_json, '$.tool_calls'), 0)
                    ELSE 0 END), 0) AS reported_tool_calls
            FROM turns WHERE task_id=?
            """,
            (task_id,),
        )
        tool_count = int(self.db.scalar(
            "SELECT COUNT(*) FROM tool_calls WHERE task_id=?", (task_id,)
        ) or 0)
        delivery_count = int(self.db.scalar(
            "SELECT COUNT(*) FROM deliveries WHERE task_id=?", (task_id,)
        ) or 0)
        return {
            "turn_count": int(row["turn_count"] or 0) if row else 0,
            "total_tokens": int(row["total_tokens"] or 0) if row else 0,
            "model_calls": int(row["model_calls"] or 0) if row else 0,
            "tool_calls": tool_count,
            "delivery_count": delivery_count,
        }

    def turns(self, task_id: str, limit: int = 500) -> list[Turn]:
        rows = self.db.query(
            "SELECT * FROM turns WHERE task_id=? ORDER BY created_at DESC LIMIT ?",
            (task_id, max(1, int(limit))),
        )
        return [_turn(r) for r in rows]


class BudgetRepository:
    def __init__(self, db: Database):
        self.db = db

    def add(self, event: BudgetEvent) -> BudgetEvent:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO budget_events(
                    id, task_id, kind, limit_value, observed_value, action, note, created_at
                ) VALUES (?,?,?,?,?,?,?,?)
                """,
                (
                    event.id, event.task_id, event.kind, event.limit_value,
                    event.observed_value, event.action, event.note, event.created_at,
                ),
            )
        return event

    def list(self, task_id: str, limit: int = 100) -> list[BudgetEvent]:
        rows = self.db.query(
            "SELECT * FROM budget_events WHERE task_id=? ORDER BY created_at DESC LIMIT ?",
            (task_id, max(1, int(limit))),
        )
        return [
            BudgetEvent(
                id=r["id"], task_id=r["task_id"], kind=r["kind"],
                limit_value=r["limit_value"], observed_value=r["observed_value"],
                action=r["action"], note=r["note"], created_at=r["created_at"],
            )
            for r in rows
        ]

    # -- Execution Control Plane：预算账户账本（H1.2） ----------------------
    def open_account(
        self, scope_type: str, scope_id: str, hard_cap: dict[str, float],
        parent_account_id: str | None = None,
    ) -> dict[str, Any]:
        existing = self.get_account(scope_type, scope_id)
        if existing is not None:
            return existing
        now = utc_now()
        account_id = new_id("hba")
        self.db.execute(
            """
            INSERT INTO harness_budget_accounts(
                id, scope_type, scope_id, parent_account_id, policy_version,
                initial_grant, extension_grant, consumed, reserved, hard_cap,
                version, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                account_id, scope_type, scope_id, parent_account_id, 1,
                _dumps({}), _dumps({}), _dumps({}), _dumps({}),
                _dumps(hard_cap), 1, now, now,
            ),
        )
        return self.get_account(scope_type, scope_id) or {}

    def get_account(self, scope_type: str, scope_id: str) -> dict[str, Any] | None:
        row = self.db.query_one(
            "SELECT * FROM harness_budget_accounts WHERE scope_type=? AND scope_id=?",
            (scope_type, scope_id),
        )
        if row is None:
            return None
        return {
            "id": row["id"],
            "scope_type": row["scope_type"],
            "scope_id": row["scope_id"],
            "parent_account_id": row["parent_account_id"],
            "policy_version": int(row["policy_version"]),
            "initial_grant": _loads(row["initial_grant"], {}),
            "extension_grant": _loads(row["extension_grant"], {}),
            "consumed": _loads(row["consumed"], {}),
            "reserved": _loads(row["reserved"], {}),
            "hard_cap": _loads(row["hard_cap"], {}),
            "version": int(row["version"]),
        }

    def reserve(
        self, account_id: str, dimension: str, amount: float,
        *, event_idem: str | None = None, task_id: str | None = None,
    ) -> bool:
        """原子预留：consumed+reserved 超 hard_cap 即拒绝（事务化，并发安全）。"""
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT consumed, reserved, hard_cap FROM harness_budget_accounts WHERE id=?",
                (account_id,),
            ).fetchone()
            if row is None:
                return False
            consumed = _loads(row["consumed"], {})
            reserved = _loads(row["reserved"], {})
            hard_cap = _loads(row["hard_cap"], {})
            cap = float(hard_cap.get(dimension, float("inf")))
            if float(consumed.get(dimension, 0)) + float(reserved.get(dimension, 0)) + float(amount) > cap:
                return False
            reserved[dimension] = float(reserved.get(dimension, 0)) + float(amount)
            conn.execute(
                "UPDATE harness_budget_accounts SET reserved=?, version=version+1, updated_at=? WHERE id=?",
                (_dumps(reserved), utc_now(), account_id),
            )
            if event_idem:
                conn.execute(
                    """
                    INSERT INTO harness_budget_events(
                        id, task_id, dimension, amount, source, measurement_status,
                        idempotency_key, created_at
                    ) VALUES (?,?,?,?,?,?,?,?)
                    """,
                    (new_id("hbe"), task_id, dimension, float(amount), "reserve",
                     "estimated", event_idem, utc_now()),
                )
        return True

    def settle(self, account_id: str, dimension: str, amount: float) -> bool:
        """预留转结算：reserved 减、consumed 加（事务化）。"""
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT consumed, reserved FROM harness_budget_accounts WHERE id=?",
                (account_id,),
            ).fetchone()
            if row is None:
                return False
            consumed = _loads(row["consumed"], {})
            reserved = _loads(row["reserved"], {})
            amount = float(amount)
            reserved[dimension] = max(float(reserved.get(dimension, 0)) - amount, 0.0)
            consumed[dimension] = float(consumed.get(dimension, 0)) + amount
            conn.execute(
                "UPDATE harness_budget_accounts SET consumed=?, reserved=?, version=version+1, updated_at=? WHERE id=?",
                (_dumps(consumed), _dumps(reserved), utc_now(), account_id),
            )
        return True

    def extend_account_grant(
        self, account_id: str, extension_grant: dict[str, Any], hard_cap: dict[str, Any],
    ) -> None:
        """审批通过后扩容账户：extension_grant 合并 + hard_cap 累加（事务化）。"""
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE harness_budget_accounts SET extension_grant=?, hard_cap=?, version=version+1, updated_at=? WHERE id=?",
                (
                    json.dumps(extension_grant, ensure_ascii=False),
                    json.dumps(hard_cap), utc_now(), account_id,
                ),
            )

    def create_grant(
        self, task_id: str, requested: dict[str, Any],
        supervisor_run_id: str | None = None, evidence_refs: list[str] | None = None,
        reason: str = "",
    ) -> dict[str, Any]:
        grant_id = new_id("hbg")
        self.db.execute(
            """
            INSERT INTO harness_budget_grants(
                id, task_id, supervisor_run_id, requested_budget, decision,
                reason, evidence_refs, created_at
            ) VALUES (?,?,?,?,?,?,?,?)
            """,
            (grant_id, task_id, supervisor_run_id, _dumps(requested), "pending",
             reason, _dumps(evidence_refs or []), utc_now()),
        )
        return self.get_grant(grant_id) or {}

    def get_grant(self, grant_id: str) -> dict[str, Any] | None:
        row = self.db.query_one(
            "SELECT * FROM harness_budget_grants WHERE id=?", (grant_id,)
        )
        if row is None:
            return None
        return {
            "id": row["id"], "task_id": row["task_id"],
            "supervisor_run_id": row["supervisor_run_id"],
            "requested_budget": _loads(row["requested_budget"], {}),
            "approved_budget": _loads(row["approved_budget"], {}),
            "decision": row["decision"], "reason": row["reason"],
            "evidence_refs": _loads(row["evidence_refs"], []),
            "created_at": row["created_at"], "decided_at": row["decided_at"],
        }

    def decide_grant_atomic(
        self, grant_id: str, decision: str, approved: dict[str, Any], reason: str,
    ) -> dict[str, Any] | None:
        """Pending-only decision; approval extension and grant update share one transaction."""
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM harness_budget_grants WHERE id=? AND decision='pending'",
                (grant_id,),
            ).fetchone()
            if row is None:
                return None
            if decision == "approve":
                account = conn.execute(
                    "SELECT * FROM harness_budget_accounts WHERE scope_type='task' AND scope_id=?",
                    (row["task_id"],),
                ).fetchone()
                if account is None:
                    raise ValueError("预算账户不存在，无法批准扩容")
                hard_cap = _loads(account["hard_cap"], {})
                extension = _loads(account["extension_grant"], {})
                if not isinstance(hard_cap, dict) or not isinstance(extension, dict):
                    raise ValueError("预算账户数据损坏，无法批准扩容")
                for dim in approved:
                    if dim not in hard_cap:
                        raise ValueError(f"未知预算维度：{dim}")
                merged_ext = {**extension, **approved}
                merged_cap = {**hard_cap}
                for dim, amount in approved.items():
                    merged_cap[dim] = float(merged_cap.get(dim, 0.0)) + float(amount)
                conn.execute(
                    "UPDATE harness_budget_accounts SET extension_grant=?, hard_cap=?, "
                    "version=version+1, updated_at=? WHERE id=?",
                    (
                        _dumps(merged_ext), json.dumps(merged_cap, ensure_ascii=False),
                        utc_now(), account["id"],
                    ),
                )
            cur = conn.execute(
                "UPDATE harness_budget_grants SET decision=?, approved_budget=?, reason=?, "
                "decided_at=? WHERE id=? AND decision='pending'",
                (decision, _dumps(approved), reason, utc_now(), grant_id),
            )
            if cur.rowcount != 1:
                raise ValueError("预算申请状态已变化，请刷新后重试")
        return self.get_grant(grant_id)

    def decide_grant(self, grant_id: str, decision: str, approved: dict[str, Any], reason: str) -> dict[str, Any] | None:
        """Pending-only CAS update; already-decided grants are never mutated again."""
        changed = self.db.execute_count(
            "UPDATE harness_budget_grants SET decision=?, approved_budget=?, reason=?, decided_at=? "
            "WHERE id=? AND decision='pending'",
            (decision, _dumps(approved), reason, utc_now(), grant_id),
        )
        if changed != 1:
            return None
        return self.get_grant(grant_id)


class RecoveryRepository:
    """Manual resolution of uncertain deliveries; never auto-replays."""

    def __init__(self, db: Database):
        self.db = db

    def list_uncertain(self) -> list[Delivery]:
        rows = self.db.query(
            "SELECT * FROM deliveries WHERE status='uncertain' ORDER BY created_at"
        )
        return [_delivery(r) for r in rows]

    def actions(self, delivery_id: str) -> list[RecoveryAction]:
        rows = self.db.query(
            "SELECT * FROM recovery_actions WHERE delivery_id=? ORDER BY created_at", (delivery_id,)
        )
        return [_recovery_action(r) for r in rows]

    def resolve(
        self,
        delivery_id: str,
        action: str,
        *,
        actor: str = "user",
        note: str | None = None,
        force: bool = False,
    ) -> tuple[Delivery | None, str]:
        if action not in {"requeue", "discard", "accept"}:
            return None, "未知恢复动作"
        now = utc_now()
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM deliveries WHERE id=?", (delivery_id,)).fetchone()
            if row is None:
                return None, "投递不存在"
            if row["status"] != "uncertain":
                return None, f"投递状态为 {row['status']}，不能执行人工恢复"
            effect_count = int(conn.execute(
                "SELECT COUNT(*) FROM external_effects WHERE delivery_id=? "
                "AND status IN ('started','succeeded','uncertain')", (delivery_id,)
            ).fetchone()[0])
            if action == "requeue":
                collab = conn.execute(
                    "SELECT status FROM collaborations WHERE id=?", (row["collaboration_id"],)
                ).fetchone()
                if collab is None or collab["status"] != "running":
                    return None, "协作未处于 running，不能重新投递"
                if effect_count and not force:
                    return None, "该投递已产生外部副作用，需人工核验后 force=True 或选择 accept/discard"
                new_status = "queued"
                conn.execute(
                    "UPDATE deliveries SET status=?, error=NULL, claimed_at=NULL, completed_at=NULL WHERE id=?",
                    (new_status, delivery_id),
                )
                conn.execute(
                    "UPDATE external_effects SET status='requeued', error=?, updated_at=? "
                    "WHERE delivery_id=? AND status='uncertain'",
                    (note or "人工核验后强制重新投递", now, delivery_id),
                )
            elif action == "accept":
                new_status = "completed"
                conn.execute(
                    "UPDATE deliveries SET status=?, error=?, completed_at=? WHERE id=?",
                    (new_status, note or "人工核验确认外部操作已完成", now, delivery_id),
                )
                conn.execute(
                    "UPDATE external_effects SET status='accepted', error=?, updated_at=? "
                    "WHERE delivery_id=? AND status='uncertain'",
                    (note or "人工核验确认已完成", now, delivery_id),
                )
            else:
                new_status = "failed"
                conn.execute(
                    "UPDATE deliveries SET status=?, error=?, completed_at=? WHERE id=?",
                    (new_status, note or "人工核验后放弃恢复", now, delivery_id),
                )
                conn.execute(
                    "UPDATE external_effects SET status='discarded', error=?, updated_at=? "
                    "WHERE delivery_id=? AND status='uncertain'",
                    (note or "人工核验后放弃恢复", now, delivery_id),
                )
            conn.execute(
                """
                INSERT INTO recovery_actions(
                    id, delivery_id, action, actor, note, before_status, after_status, created_at
                ) VALUES (?,?,?,?,?,?,?,?)
                """,
                (new_id("rec"), delivery_id, action, actor, note, "uncertain", new_status, now),
            )
            updated = conn.execute("SELECT * FROM deliveries WHERE id=?", (delivery_id,)).fetchone()
        return (_delivery(updated) if updated else None), "ok"


class ExternalEffectRepository:
    def __init__(self, db: Database):
        self.db = db

    def start(
        self,
        *,
        effect_id: str,
        idempotency_key: str,
        session_id: str,
        tool_name: str,
        delivery_id: str | None = None,
        turn_id: str | None = None,
        task_id: str | None = None,
        tool_call_id: str | None = None,
        args_hash: str | None = None,
        policy: str = "unknown",
        idempotency_scope: str | None = None,
    ) -> ExternalEffect:
        now = utc_now()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO external_effects(
                    id, idempotency_key, delivery_id, session_id, turn_id, task_id,
                    tool_call_id, tool_name, status, args_hash, policy,
                    idempotency_scope, attempt_count, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    effect_id, idempotency_key, delivery_id, session_id, turn_id, task_id,
                    tool_call_id, tool_name, "started", args_hash, policy,
                    idempotency_scope, 1, now, now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM external_effects WHERE idempotency_key=?", (idempotency_key,)
            ).fetchone()
        assert row is not None
        return _external_effect(row)

    def get_by_key(self, idempotency_key: str) -> ExternalEffect | None:
        row = self.db.query_one(
            "SELECT * FROM external_effects WHERE idempotency_key=?", (idempotency_key,)
        )
        return _external_effect(row) if row else None

    def reopen(self, idempotency_key: str, reason: str | None = None) -> ExternalEffect | None:
        """Allow a manually approved retry to execute under the same key."""
        now = utc_now()
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE external_effects SET status='started', error=?, result_json=NULL, "
                "attempt_count=attempt_count+1, updated_at=? WHERE idempotency_key=?",
                (reason or "人工核验后重新执行", now, idempotency_key),
            )
            row = conn.execute(
                "SELECT * FROM external_effects WHERE idempotency_key=?", (idempotency_key,)
            ).fetchone()
        return _external_effect(row) if row else None

    def finish(
        self,
        *,
        idempotency_key: str,
        status: str,
        result: str | None = None,
        error: str | None = None,
    ) -> None:
        self.db.execute(
            "UPDATE external_effects SET status=?, result_json=COALESCE(result_json, ?), "
            "error=?, updated_at=? WHERE idempotency_key=? AND status='started'",
            (status, result, error, utc_now(), idempotency_key),
        )

    def mark_running_uncertain(self, reason: str = "进程中断，外部操作结果未知") -> int:
        rows = self.db.query("SELECT id FROM external_effects WHERE status='started'")
        for row in rows:
            self.db.execute(
                "UPDATE external_effects SET status='uncertain', error=?, updated_at=? WHERE id=?",
                (reason, utc_now(), row["id"]),
            )
        return len(rows)

    def mark_turn_uncertain(self, turn_id: str, reason: str) -> int:
        rows = self.db.query(
            "SELECT id FROM external_effects WHERE turn_id=? AND status='started'",
            (turn_id,),
        )
        # A started effect is unknown; a succeeded one already has a result and
        # must keep that known outcome.
        for row in rows:
            self.db.execute(
                "UPDATE external_effects SET status='uncertain', error=?, updated_at=? WHERE id=?",
                (reason, utc_now(), row["id"]),
            )
        return len(rows)

    def list_by_delivery(self, delivery_id: str) -> list[ExternalEffect]:
        rows = self.db.query(
            "SELECT * FROM external_effects WHERE delivery_id=? ORDER BY created_at", (delivery_id,)
        )
        return [_external_effect(r) for r in rows]

    def list_recent_for_session(self, session_id: str, limit: int = 20) -> list[ExternalEffect]:
        rows = self.db.query(
            "SELECT * FROM external_effects WHERE session_id=? "
            "ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (session_id, max(1, int(limit))),
        )
        return [_external_effect(r) for r in reversed(rows)]

    def count_uncertain(self, session_ids: list[str] | None = None) -> int:
        """待人工核验的不确定外部副作用数量（A05 恢复闸门）。

        不传 ``session_ids`` 时统计全部；传入时只统计这些会话的条目。
        """
        if session_ids:
            placeholders = ",".join("?" for _ in session_ids)
            row = self.db.query_one(
                f"SELECT COUNT(*) AS n FROM external_effects WHERE status='uncertain' "
                f"AND session_id IN ({placeholders})",
                tuple(session_ids),
            )
        else:
            row = self.db.query_one(
                "SELECT COUNT(*) AS n FROM external_effects WHERE status='uncertain'"
            )
        return int(row["n"]) if row else 0


class TurnErrorRepository:
    """Persistent structured errors per turn (H1 contract §3).

    ``add`` receives the already-built ``AgentError.to_dict()`` merged with
    finalization context (turn_status, partial_text_saved, ...). The payload
    passes through ``redact_obj`` one more time before persistence; the
    flattened columns are query-friendly copies, never a second source of
    truth.
    """

    def __init__(self, db: Database):
        self.db = db

    def add(
        self,
        session_id: str | None,
        turn_id: str | None,
        error_dict: dict[str, Any],
    ) -> str:
        payload = redact_obj(dict(error_dict or {}))
        retryable = 1 if payload.get("retryable") else 0
        record_id = new_id("terr")
        self.db.execute(
            """
            INSERT INTO turn_errors(
                id, session_id, turn_id, category, code, http_status,
                request_id, retryable, payload_json, created_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (
                record_id, session_id, turn_id,
                str(payload.get("category") or "Unknown"),
                str(payload.get("code") or "unknown"),
                payload.get("http_status"),
                payload.get("request_id"),
                retryable,
                _dumps(payload),
                utc_now(),
            ),
        )
        return record_id

    @staticmethod
    def _row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "session_id": row["session_id"],
            "turn_id": row["turn_id"],
            "category": row["category"],
            "code": row["code"],
            "http_status": row["http_status"],
            "request_id": row["request_id"],
            "retryable": bool(row["retryable"]),
            "payload": _loads(row["payload_json"], {}),
            "created_at": row["created_at"],
        }

    def list_by_turn(self, turn_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM turn_errors WHERE turn_id=? ORDER BY created_at ASC",
            (turn_id,),
        )
        return [self._row(r) for r in rows]

    def latest_for_session(self, session_id: str) -> dict[str, Any] | None:
        row = self.db.query_one(
            "SELECT * FROM turn_errors WHERE session_id=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (session_id,),
        )
        return self._row(row) if row else None

    def list_recent_for_session(self, session_id: str, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM turn_errors WHERE session_id=? "
            "ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (session_id, max(1, int(limit))),
        )
        return [self._row(r) for r in rows]

    def list_recent(self, limit: int = 200) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM turn_errors ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (max(1, int(limit)),),
        )
        return [self._row(r) for r in rows]


class SettingsRepository:
    def __init__(self, db: Database):
        self.db = db

    def get(self, key: str, default: str | None = None) -> str | None:
        row = self.db.query_one("SELECT value FROM settings WHERE key=?", (key,))
        return row["value"] if row else default

    def set(self, key: str, value: str) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO settings(key, value) VALUES (?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    def get_json(self, key: str, default: Any = None) -> Any:
        value = self.get(key)
        return _loads(value, default)

    def set_json(self, key: str, value: Any) -> None:
        self.set(key, _dumps(value))


class ExecutionEventRepository:
    def __init__(self, db: Database):
        self.db = db

    def add(self, event: ExecutionEvent) -> ExecutionEvent:
        now = event.created_at or utc_now()

        def _write(conn) -> None:
            conn.execute(
                """
                INSERT INTO execution_events(
                    id, session_id, turn_id, task_id, collaboration_id, kind,
                    tool_name, status, payload_json, created_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    event.id, event.session_id, event.turn_id, event.task_id,
                    event.collaboration_id, event.kind, event.tool_name,
                    event.status, _dumps(event.payload), now,
                ),
            )

        # A10：审计写入是每轮最频繁的热路径之一，交给写线程。
        self.db.run_transaction(_write)
        event.created_at = now
        return event

    def add_many(self, events: list[ExecutionEvent]) -> int:
        """A08/A10：批量落库（一个事务、一条多值 INSERT）。

        审计写入由 ``AsyncExecutionEventWriter`` 攒批后调用这里，
        避免每条事件一次事务。
        """
        if not events:
            return 0
        rows = [
            (
                event.id, event.session_id, event.turn_id, event.task_id,
                event.collaboration_id, event.kind, event.tool_name,
                event.status, _dumps(event.payload), event.created_at or utc_now(),
            )
            for event in events
        ]
        placeholders = ",".join("(?,?,?,?,?,?,?,?,?,?)" for _ in rows)
        flat = [value for row in rows for value in row]

        def _write(conn) -> None:
            conn.execute(
                f"INSERT INTO execution_events("
                f"id, session_id, turn_id, task_id, collaboration_id, kind,"
                f" tool_name, status, payload_json, created_at"
                f") VALUES {placeholders}",
                flat,
            )

        self.db.run_transaction(_write)
        return len(rows)

    def list(
        self,
        *,
        session_id: str | None = None,
        turn_id: str | None = None,
        kind: str | None = None,
        limit: int = 200,
    ) -> list[ExecutionEvent]:
        clauses: list[str] = []
        params: list[Any] = []
        if session_id:
            clauses.append("session_id=?")
            params.append(session_id)
        if turn_id:
            clauses.append("turn_id=?")
            params.append(turn_id)
        if kind:
            clauses.append("kind=?")
            params.append(kind)
        sql = "SELECT * FROM execution_events"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(max(1, int(limit)))
        return [
            ExecutionEvent(
                id=r["id"], session_id=r["session_id"], turn_id=r["turn_id"],
                task_id=r["task_id"], collaboration_id=r["collaboration_id"],
                kind=r["kind"], tool_name=r["tool_name"], status=r["status"],
                payload=_loads(r["payload_json"], {}), created_at=r["created_at"],
            )
            for r in self.db.query(sql, params)
        ]


def _memory_space(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "kind": row["kind"],
        "owner_id": row["owner_id"],
        "name": row["name"],
        "workgroup_id": row["workgroup_id"],
        "status": row["status"],
        "created_at": row["created_at"],
        "archived_at": row["archived_at"],
    }


def _memory_entry(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "space_id": row["space_id"],
        "kind": row["kind"],
        "title": row["title"],
        "content": row["content"],
        "source": row["source"],
        "contributed_session_id": row["contributed_session_id"],
        "content_hash": row["content_hash"],
        "lineage_id": row["lineage_id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "deleted_at": row["deleted_at"],
    }


class MemorySpaceRepository:
    def __init__(self, db: Database):
        self.db = db

    def get(self, space_id: str) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM memory_spaces WHERE id=?", (space_id,))
        return _memory_space(row) if row else None

    def find(
        self,
        kind: str,
        *,
        owner_id: str | None = None,
        workgroup_id: str | None = None,
    ) -> dict[str, Any] | None:
        sql = "SELECT * FROM memory_spaces WHERE kind=?"
        params: list[Any] = [kind]
        if owner_id is not None:
            sql += " AND owner_id=?"
            params.append(owner_id)
        if workgroup_id is not None:
            sql += " AND workgroup_id=?"
            params.append(workgroup_id)
        row = self.db.query_one(sql, params)
        return _memory_space(row) if row else None

    def upsert(
        self,
        space_id: str,
        kind: str,
        *,
        owner_id: str | None = None,
        name: str | None = None,
        workgroup_id: str | None = None,
    ) -> dict[str, Any]:
        existing = self.get(space_id)
        if existing is not None:
            return existing
        now = utc_now()
        self.db.execute(
            """
            INSERT INTO memory_spaces(id, kind, owner_id, name, workgroup_id, status, created_at, archived_at)
            VALUES (?,?,?,?,?, 'active', ?, NULL)
            """,
            (space_id, kind, owner_id, name, workgroup_id, now),
        )
        return self.get(space_id)  # type: ignore[return-value]

    def list(self, *, kind: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM memory_spaces"
        clauses: list[str] = []
        params: list[Any] = []
        if kind:
            clauses.append("kind=?")
            params.append(kind)
        if status:
            clauses.append("status=?")
            params.append(status)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at ASC"
        return [_memory_space(r) for r in self.db.query(sql, params)]

    def archive(self, space_id: str) -> None:
        self.db.execute(
            "UPDATE memory_spaces SET status='archived', archived_at=? WHERE id=? AND status='active'",
            (utc_now(), space_id),
        )

    def delete(self, space_id: str) -> None:
        self.db.execute("DELETE FROM memory_spaces WHERE id=?", (space_id,))


class MemoryEntryRepository:
    def __init__(self, db: Database):
        self.db = db

    def get(self, entry_id: str) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM memory_entries WHERE id=?", (entry_id,))
        return _memory_entry(row) if row else None

    def list(
        self,
        space_id: str,
        *,
        query: str | None = None,
        kind: str | None = None,
        include_deleted: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM memory_entries WHERE space_id=?"
        params: list[Any] = [space_id]
        if not include_deleted:
            sql += " AND deleted_at IS NULL"
        if kind:
            sql += " AND kind=?"
            params.append(kind)
        if query and query.strip():
            sql += " AND (title LIKE ? OR content LIKE ?)"
            term = f"%{query.strip()}%"
            params.extend([term, term])
        sql += " ORDER BY created_at ASC LIMIT ? OFFSET ?"
        params.extend([max(1, int(limit)), max(0, int(offset))])
        return [_memory_entry(r) for r in self.db.query(sql, params)]

    def list_active(self, space_id: str) -> list[dict[str, Any]]:
        return self.list(space_id, include_deleted=False)

    def search(self, query: str, *, space_kind: str | None = None) -> list[dict[str, Any]]:
        term = f"%{query.strip()}%"
        sql = (
            "SELECT e.* FROM memory_entries e JOIN memory_spaces s ON s.id=e.space_id "
            "WHERE e.deleted_at IS NULL AND (e.title LIKE ? OR e.content LIKE ?)"
        )
        params: list[Any] = [term, term]
        if space_kind:
            sql += " AND s.kind=?"
            params.append(space_kind)
        sql += " ORDER BY e.updated_at DESC LIMIT 200"
        return [_memory_entry(r) for r in self.db.query(sql, params)]

    def content_hash_exists(self, space_id: str, content_hash: str) -> bool:
        return self.db.scalar(
            "SELECT 1 FROM memory_entries WHERE space_id=? AND content_hash=? AND deleted_at IS NULL",
            (space_id, content_hash),
        ) is not None

    def create(self, entry: dict[str, Any]) -> dict[str, Any]:
        now = utc_now()
        self.db.execute(
            """
            INSERT INTO memory_entries(
                id, space_id, kind, title, content, source, contributed_session_id,
                content_hash, lineage_id, created_at, updated_at, deleted_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL)
            """,
            (
                entry["id"], entry["space_id"], entry.get("kind", "note"), entry.get("title"),
                entry["content"], entry.get("source", "auto"), entry.get("contributed_session_id"),
                entry.get("content_hash"), entry.get("lineage_id"), now, now,
            ),
        )
        return self.get(entry["id"])  # type: ignore[return-value]

    def update(self, entry_id: str, *, title: str | None, content: str, content_hash: str) -> None:
        self.db.execute(
            "UPDATE memory_entries SET title=?, content=?, content_hash=?, updated_at=? WHERE id=?",
            (title, content, content_hash, utc_now(), entry_id),
        )

    def soft_delete(self, entry_id: str) -> None:
        self.db.execute(
            "UPDATE memory_entries SET deleted_at=?, updated_at=? WHERE id=? AND deleted_at IS NULL",
            (utc_now(), utc_now(), entry_id),
        )

    def restore(self, entry_id: str) -> None:
        self.db.execute(
            "UPDATE memory_entries SET deleted_at=NULL, updated_at=? WHERE id=?",
            (utc_now(), entry_id),
        )

    def hard_delete(self, entry_id: str) -> None:
        self.db.execute("DELETE FROM memory_entries WHERE id=?", (entry_id,))

    def delete_for_space(self, space_id: str) -> None:
        self.db.execute("DELETE FROM memory_entries WHERE space_id=?", (space_id,))


class MemoryGrantRepository:
    def __init__(self, db: Database):
        self.db = db

    @staticmethod
    def _row(row: sqlite3.Row) -> dict[str, Any]:
        return dict(row)

    def get(self, grant_id: str) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM memory_grants WHERE id=?", (grant_id,))
        return self._row(row) if row else None

    def effective(
        self,
        session_id: str,
        space_id: str,
        permission: str,
        *,
        now_iso: str,
    ) -> dict[str, Any] | None:
        row = self.db.query_one(
            """
            SELECT * FROM memory_grants
            WHERE session_id=? AND space_id=? AND permission=?
              AND revoked_at IS NULL
              AND (expires_at IS NULL OR expires_at > ?)
            ORDER BY created_at ASC
            """,
            (session_id, space_id, permission, now_iso),
        )
        return self._row(row) if row else None

    def list(
        self,
        *,
        session_id: str | None = None,
        space_id: str | None = None,
        permission: str | None = None,
        include_revoked: bool = False,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM memory_grants WHERE 1=1"
        params: list[Any] = []
        if session_id:
            sql += " AND session_id=?"
            params.append(session_id)
        if space_id:
            sql += " AND space_id=?"
            params.append(space_id)
        if permission:
            sql += " AND permission=?"
            params.append(permission)
        if not include_revoked:
            sql += " AND revoked_at IS NULL"
        sql += " ORDER BY created_at ASC"
        return [self._row(r) for r in self.db.query(sql, params)]

    def upsert(
        self,
        *,
        grant_id: str,
        session_id: str,
        space_id: str,
        permission: str,
        mode: str,
        expires_at: str | None,
        granted_by: str,
        reason: str | None,
    ) -> dict[str, Any]:
        now = utc_now()
        self.db.execute(
            """
            INSERT INTO memory_grants(
                id, session_id, space_id, permission, mode, expires_at, revoked_at,
                consumed_at, granted_by, reason, created_at
            ) VALUES (?,?,?,?,?,?, NULL, NULL, ?, ?, ?)
            ON CONFLICT(session_id, space_id, permission) DO UPDATE SET
                mode=excluded.mode, expires_at=excluded.expires_at,
                revoked_at=NULL, consumed_at=NULL, granted_by=excluded.granted_by,
                reason=excluded.reason, created_at=excluded.created_at
            """,
            (grant_id, session_id, space_id, permission, mode, expires_at, granted_by, reason, now),
        )
        return self.get(grant_id)  # type: ignore[return-value]

    def revoke(
        self,
        *,
        grant_id: str | None = None,
        session_id: str | None = None,
        space_id: str | None = None,
        permission: str | None = None,
    ) -> int:
        clauses = ["revoked_at IS NULL"]
        params: list[Any] = [utc_now()]
        if grant_id:
            clauses.append("id=?")
            params.append(grant_id)
        if session_id:
            clauses.append("session_id=?")
            params.append(session_id)
        if space_id:
            clauses.append("space_id=?")
            params.append(space_id)
        if permission:
            clauses.append("permission=?")
            params.append(permission)
        cur = self.db.execute_count(
            f"UPDATE memory_grants SET revoked_at=? WHERE " + " AND ".join(clauses),
            params,
        )
        return int(cur or 0)

    def consume(self, grant_id: str) -> None:
        now = utc_now()
        self.db.execute(
            "UPDATE memory_grants SET revoked_at=?, consumed_at=? WHERE id=? AND revoked_at IS NULL",
            (now, now, grant_id),
        )

    def prune_expired(self, *, now_iso: str) -> int:
        """Mark expired non-revoked grants revoked. Returns affected count."""
        cur = self.db.execute_count(
            "UPDATE memory_grants SET revoked_at=? "
            "WHERE revoked_at IS NULL AND expires_at IS NOT NULL AND expires_at <= ?",
            (now_iso, now_iso),
        )
        return int(cur or 0)

    def delete_for_session(self, session_id: str) -> None:
        self.db.execute("DELETE FROM memory_grants WHERE session_id=?", (session_id,))

    def delete_for_space(self, space_id: str) -> None:
        self.db.execute("DELETE FROM memory_grants WHERE space_id=?", (space_id,))


class MemoryAccessLogRepository:
    def __init__(self, db: Database):
        self.db = db

    def add(
        self,
        *,
        session_id: str | None,
        space_id: str | None,
        action: str,
        entry_id: str | None = None,
        reason: str | None = None,
        source: str | None = "policy",
    ) -> dict[str, Any]:
        entry = {
            "id": new_id("mlog"),
            "session_id": session_id,
            "space_id": space_id,
            "action": action,
            "entry_id": entry_id,
            "reason": reason,
            "source": source,
            "at": utc_now(),
        }
        self.db.execute(
            """
            INSERT INTO memory_access_log(id, session_id, space_id, action, entry_id, reason, source, at)
            VALUES (?,?,?,?,?,?,?,?)
            """,
            (
                entry["id"], entry["session_id"], entry["space_id"], entry["action"],
                entry["entry_id"], entry["reason"], entry["source"], entry["at"],
            ),
        )
        return entry

    def list(
        self,
        *,
        session_id: str | None = None,
        space_id: str | None = None,
        action: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM memory_access_log WHERE 1=1"
        params: list[Any] = []
        if session_id:
            sql += " AND session_id=?"
            params.append(session_id)
        if space_id:
            sql += " AND space_id=?"
            params.append(space_id)
        if action:
            sql += " AND action=?"
            params.append(action)
        sql += " ORDER BY at DESC, rowid DESC LIMIT ? OFFSET ?"
        params.extend([max(1, int(limit)), max(0, int(offset))])
        return [dict(r) for r in self.db.query(sql, params)]


class MemoryWorkgroupRepository:
    def __init__(self, db: Database):
        self.db = db

    def add_member(self, workgroup_id: str, session_id: str, role: str = "member") -> None:
        self.db.execute(
            """
            INSERT INTO memory_workgroup_members(workgroup_id, session_id, role, joined_at, left_at)
            VALUES (?,?,?,?,NULL)
            ON CONFLICT(workgroup_id, session_id) DO UPDATE SET
                role=excluded.role, joined_at=excluded.joined_at, left_at=NULL
            """,
            (workgroup_id, session_id, role, utc_now()),
        )

    def remove_member(self, workgroup_id: str, session_id: str) -> None:
        self.db.execute(
            "UPDATE memory_workgroup_members SET left_at=? WHERE workgroup_id=? AND session_id=? AND left_at IS NULL",
            (utc_now(), workgroup_id, session_id),
        )

    def list_members(self, workgroup_id: str, *, active_only: bool = True) -> list[dict[str, Any]]:
        sql = "SELECT * FROM memory_workgroup_members WHERE workgroup_id=?"
        if active_only:
            sql += " AND left_at IS NULL"
        sql += " ORDER BY joined_at ASC"
        return [dict(r) for r in self.db.query(sql, (workgroup_id,))]

    def active_workgroups_for_session(self, session_id: str) -> list[str]:
        rows = self.db.query(
            "SELECT workgroup_id FROM memory_workgroup_members WHERE session_id=? AND left_at IS NULL",
            (session_id,),
        )
        return [r["workgroup_id"] for r in rows]


class MemorySettingRepository:
    def __init__(self, db: Database):
        self.db = db

    def all(self) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for row in self.db.query("SELECT key, value FROM memory_settings"):
            result[row["key"]] = _loads(row["value"], None)
        return result

    def set(self, key: str, value: Any) -> None:
        self.db.execute(
            """
            INSERT INTO memory_settings(key, value) VALUES (?,?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value
            """,
            (key, _dumps(value)),
        )


class MemoryRepository:
    """Aggregate facade for the long-term memory M0 tables."""

    def __init__(self, db: Database):
        self.db = db
        self.spaces = MemorySpaceRepository(db)
        self.entries = MemoryEntryRepository(db)
        self.grants = MemoryGrantRepository(db)
        self.access_log = MemoryAccessLogRepository(db)
        self.workgroups = MemoryWorkgroupRepository(db)
        self.settings = MemorySettingRepository(db)


class HarnessRepository:
    """H1 diagnostics tables: guard events and per-engine settings.

    R2.3: these two queries used to live in ``AppService`` with inline SQL. The
    application layer must not own SQL, and the SQL must not move with a method
    into a domain service either — so it lives here once.
    """

    def __init__(self, db: Database):
        self.db = db

    def execution_control(self, task: Task) -> dict[str, Any] | None:
        """控制状态 + 最新检查点（不泄内部快照内容）。"""
        cp_id = (task.progress or {}).get("control_checkpoint")
        checkpoint = None
        if cp_id:
            row = self.db.query_one(
                "SELECT id, reason, at FROM harness_checkpoints WHERE id=?",
                (cp_id,),
            )
            if row is not None:
                checkpoint = {
                    "checkpoint_id": row["id"], "created_at": row["at"],
                    "reason": row["reason"] or "", "restorable": True,
                    "checksum": "", "policy_version": 1, "recovery_status": "pending",
                }
        return {
            "task_id": task.id,
            "execution_status": task.status,
            "control_status": (task.progress or {}).get("control_status"),
            "pause_reason": (task.progress or {}).get("control_reason"),
            "latest_checkpoint_id": cp_id or None,
            "checkpoint": checkpoint,
        }

    def checkpoints(self, task_id: str, limit: int = 20) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT id, reason, at FROM harness_checkpoints "
            "WHERE task_id=? ORDER BY rowid DESC LIMIT ?",
            (task_id, max(1, int(limit))),
        )
        return [
            {
                "checkpoint_id": r["id"], "task_id": task_id,
                "created_at": r["at"], "reason": r["reason"] or "",
                "restorable": True, "checksum": "", "policy_version": 1,
                "recovery_status": "pending",
            }
            for r in rows
        ]

    def budget_requests(self, task_id: str, limit: int = 20) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM harness_budget_grants WHERE task_id=? ORDER BY created_at DESC LIMIT ?",
            (task_id, max(1, int(limit))),
        )
        return [_grant(r) for r in rows]

    def record_manifest(self, manifest: dict[str, Any]) -> None:
        import json as _json

        self.db.execute(
            """
            INSERT INTO context_manifests(
                id, turn_id, step, source_message_ids_json,
                source_conversation_ids_json, native_session_id, adapter_id,
                context_session_id, recorded_at, intent_audit_json
            ) VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (
                manifest["manifest_id"], manifest["turn_id"], int(manifest["step"]),
                _json.dumps(manifest["source_message_ids"], ensure_ascii=False),
                _json.dumps(manifest["source_conversation_ids"], ensure_ascii=False),
                manifest["native_session_id"], manifest.get("adapter_id", "pydantic_ai"),
                manifest["context_session_id"], manifest["recorded_at"],
                _json.dumps(manifest.get("intent_audit") or {}, ensure_ascii=False),
            ),
        )

    def list_context_manifests(
        self, session_id: str, *, limit: int = 200, include_internal: bool = False,
    ) -> list[dict[str, Any]]:
        """正常注入审计读取入口：默认排除 ContextManager 的内部审计命名空间。

        CompactionAudit 复用 context_manifests 存储但不属于“每轮模型请求注入”
        语义，因此由 ``adapter_id`` 严格隔离（不依赖 step=901）。
        """
        sql = "SELECT * FROM context_manifests WHERE context_session_id=?"
        params: list[Any] = [session_id]
        if not include_internal:
            sql += " AND adapter_id NOT LIKE 'context_manager%'"
        sql += " ORDER BY recorded_at DESC, step DESC LIMIT ?"
        params.append(max(1, int(limit)))
        return [dict(row) for row in self.db.query(sql, tuple(params))]

    def list_compaction_audits(self, session_id: str, *, limit: int = 50) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM context_manifests "
            "WHERE context_session_id=? AND adapter_id=? "
            "ORDER BY recorded_at DESC LIMIT ?",
            (session_id, "context_manager_audit", max(1, int(limit))),
        )
        return [dict(row) for row in rows]

    def record_guard_event(
        self,
        *,
        session_id: str | None,
        kind: str,
        tool_name: str | None = None,
        fingerprint: str | None = None,
        count: int = 1,
        detail: dict[str, Any] | None = None,
        at: str | None = None,
    ) -> None:
        """Insert one harness_guard_events row (application layer must not SQL)."""
        from agent_workbench.domain.entities import utc_now

        self.db.execute(
            """
            INSERT INTO harness_guard_events(
                id, session_id, turn_id, kind, tool_name, fingerprint,
                count, detail_json, at
            ) VALUES (?,?,?,?,?,?,?,?,?)
            """,
            (
                new_id("hge"), session_id, None, kind, tool_name, fingerprint,
                int(count), json.dumps(detail or {}, ensure_ascii=False,
                                     separators=(",", ":")),
                at or utc_now(),
            ),
        )

    def guard_events(
        self,
        session_id: str | None = None,
        turn_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM harness_guard_events WHERE 1=1"
        params: list[Any] = []
        if session_id:
            sql += " AND session_id=?"
            params.append(session_id)
        if turn_id:
            sql += " AND turn_id=?"
            params.append(turn_id)
        sql += " ORDER BY at DESC, rowid DESC LIMIT ?"
        params.append(max(1, int(limit)))
        return [
            {
                "id": row["id"],
                "session_id": row["session_id"],
                "turn_id": row["turn_id"],
                "kind": row["kind"],
                "tool_name": row["tool_name"],
                "fingerprint": row["fingerprint"],
                "count": int(row["count"] or 1),
                "detail": _loads(row["detail_json"], {}),
                "at": row["at"],
            }
            for row in self.db.query(sql, params)
        ]

    def settings(self, engine: str) -> dict[str, Any]:
        rows = self.db.query(
            "SELECT key, value_json, updated_at FROM harness_settings WHERE engine=?",
            (engine,),
        )
        return {row["key"]: _loads(row["value_json"], None) for row in rows}

    def set_setting(self, engine: str, key: str, value: Any) -> None:
        self.db.execute(
            """
            INSERT INTO harness_settings(engine, key, value_json, updated_at)
            VALUES (?,?,?,?)
            ON CONFLICT(engine, key) DO UPDATE SET
                value_json=excluded.value_json, updated_at=excluded.updated_at
            """,
            (engine, key, _dumps(value), utc_now()),
        )


class SessionDeletionRepository:
    """Bookkeeping and the single destructive transaction of session deletion.

    ``finish`` is one transaction on purpose: reassigning collaboration members,
    dropping events and deleting the session row must not be observable half
    done. Keeping the whole transaction here also means the application layer
    never spells out DELETE FROM sessions.
    """

    def __init__(self, db: Database):
        self.db = db

    def pending(self) -> list[dict[str, Any]]:
        return [dict(row) for row in self.db.query(
            "SELECT * FROM session_deletions WHERE completed_at IS NULL"
        )]

    def exists(self, session_id: str) -> bool:
        return bool(self.db.scalar(
            "SELECT 1 FROM session_deletions WHERE session_id=?", (session_id,)
        ))

    def ensure(self, session_id: str, keep_flag: int) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO session_deletions(session_id, keep_memory) VALUES (?,?)",
            (session_id, keep_flag),
        )

    def keep_memory_choice(self, session_id: str) -> Any:
        return self.db.scalar(
            "SELECT keep_memory FROM session_deletions WHERE session_id=?", (session_id,)
        )

    def add_archive(
        self,
        session_id: str,
        name: str,
        agent_name: str,
        workspace_path: str,
        files_json: str,
    ) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO archived_session_memories VALUES (?,?,?,?,?)",
            (session_id, name, agent_name, workspace_path, files_json),
        )

    def collaboration_ids(self, session_id: str) -> list[str]:
        return [
            row["collaboration_id"]
            for row in self.db.query(
                "SELECT collaboration_id FROM collaboration_members WHERE session_id=?",
                (session_id,),
            )
        ]

    def finish(self, session_id: str) -> None:
        with self.db.transaction() as conn:
            # The original pair are required foreign keys. Preserve the remaining
            # graph of a multi-member collaboration and pause it for review.
            for group in conn.execute(
                "SELECT * FROM collaborations WHERE initiator_session_id=? OR partner_session_id=?",
                (session_id, session_id),
            ).fetchall():
                surviving = [
                    row[0] for row in conn.execute(
                        "SELECT session_id FROM collaboration_members "
                        "WHERE collaboration_id=? AND session_id<>? ORDER BY created_at,session_id",
                        (group["id"], session_id),
                    )
                ]
                if len(surviving) >= 2:
                    initiator, partner = group["initiator_session_id"], group["partner_session_id"]
                    if initiator == session_id:
                        initiator = next(member for member in surviving if member != partner)
                    else:
                        partner = next(member for member in surviving if member != initiator)
                    conn.execute(
                        "UPDATE collaborations SET initiator_session_id=?,partner_session_id=?,"
                        "status=CASE WHEN status='running' THEN 'paused' ELSE status END WHERE id=?",
                        (initiator, partner, group["id"]),
                    )
            supervisors = conn.execute("SELECT value FROM settings WHERE key='supervisors'").fetchone()
            if supervisors:
                configs = [c for c in json.loads(supervisors["value"]) if c.get("session_id") != session_id]
                for config in configs:
                    config["target_session_ids"] = [
                        s for s in config.get("target_session_ids", []) if s != session_id
                    ]
                conn.execute("UPDATE settings SET value=? WHERE key='supervisors'", (_dumps(configs),))
            for sub in conn.execute("SELECT id,source_session_ids_json FROM session_subscriptions").fetchall():
                sources = json.loads(sub["source_session_ids_json"])
                if session_id in sources:
                    remaining = [source for source in sources if source != session_id]
                    if remaining:
                        conn.execute(
                            "UPDATE session_subscriptions SET source_session_ids_json=? WHERE id=?",
                            (_dumps(remaining), sub["id"]),
                        )
                    else:
                        conn.execute("DELETE FROM session_subscriptions WHERE id=?", (sub["id"],))
            conn.execute(
                "DELETE FROM session_inbox WHERE event_seq IN (SELECT seq FROM session_events "
                "WHERE session_id=? OR source_session_id=?)",
                (session_id, session_id),
            )
            conn.execute(
                "DELETE FROM session_wake_ledger WHERE event_id IN (SELECT event_id FROM session_events "
                "WHERE session_id=? OR source_session_id=?)",
                (session_id, session_id),
            )
            conn.execute(
                "DELETE FROM session_events WHERE session_id=? OR source_session_id=?",
                (session_id, session_id),
            )
            conn.execute(
                "DELETE FROM recovery_actions WHERE delivery_id IN (SELECT id FROM deliveries "
                "WHERE sender_session_id=? OR recipient_session_id=? OR collaboration_id IN "
                "(SELECT id FROM collaborations WHERE initiator_session_id=? OR partner_session_id=?))",
                (session_id,) * 4,
            )
            conn.execute(
                "DELETE FROM deliveries WHERE sender_session_id=? OR recipient_session_id=?",
                (session_id, session_id),
            )
            conn.execute(
                "DELETE FROM collaboration_edges WHERE source_session_id=? OR target_session_id=?",
                (session_id, session_id),
            )
            conn.execute("DELETE FROM execution_events WHERE session_id=?", (session_id,))
            conn.execute("DELETE FROM external_effects WHERE session_id=?", (session_id,))
            conn.execute(
                "UPDATE tasks SET status='cancelled' WHERE owner_session_id=? "
                "AND status IN ('draft','running','paused','queued') "
                "AND NOT EXISTS (SELECT 1 FROM task_sessions WHERE task_id=tasks.id AND session_id<>?)",
                (session_id, session_id),
            )
            conn.execute("UPDATE tasks SET owner_session_id=NULL WHERE owner_session_id=?", (session_id,))
            conn.execute("DELETE FROM sessions WHERE id=?", (session_id,))
            conn.execute(
                "UPDATE session_deletions SET completed_at=CURRENT_TIMESTAMP WHERE session_id=?",
                (session_id,),
            )

    def archives(self) -> list[dict[str, Any]]:
        return [
            dict(row) for row in self.db.query(
                "SELECT a.*,d.completed_at FROM archived_session_memories a JOIN session_deletions d "
                "USING(session_id) WHERE d.completed_at IS NOT NULL ORDER BY d.completed_at DESC"
            )
        ]

    def purge_archive(self, session_id: str) -> None:
        self.db.execute(
            "DELETE FROM archived_session_memories WHERE session_id=? AND session_id IN "
            "(SELECT session_id FROM session_deletions WHERE completed_at IS NOT NULL)",
            (session_id,),
        )


class AgentGroupRepository:
    """多 Agent 群组目录与成员行（群组是协作之上的薄控制器）。"""

    def __init__(self, db: Database):
        self.db = db

    def create(self, group) -> object:
        now = utc_now()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO agent_groups(
                    id, name, objective, status, workspace_path, repo_root, repo_required,
                    speak_policy, handoff, max_rounds,
                    auto_relay, collaboration_id, task_id, ended_reason, created_at, updated_at,
                    round_no, verdict, verdict_reason, retry_limit, retry_count
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    group.id, group.name, group.objective, group.status, group.workspace_path,
                    getattr(group, "repo_root", None), 1 if getattr(group, "repo_required", False) else 0,
                    group.speak_policy, group.handoff, max(0, int(group.max_rounds)), 1 if group.auto_relay else 0,
                    group.collaboration_id, group.task_id, group.ended_reason, now, now,
                    max(0, int(getattr(group, "round_no", 0) or 0)),
                    getattr(group, "verdict", None),
                    getattr(group, "verdict_reason", None),
                    max(0, int(getattr(group, "retry_limit", 5) or 0)),
                    max(0, int(getattr(group, "retry_count", 0) or 0)),
                ),
            )
        group.created_at = now
        group.updated_at = now
        return group

    # ---- 群组会话成员快照 + 编排器状态（V3.4） --------------------------
    def snapshot_group_session_members(self, group_session_id: str, rows: list[dict[str, Any]]) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                "DELETE FROM group_session_members WHERE group_session_id=?", (group_session_id,)
            )
            for row in rows:
                conn.execute(
                    """
                    INSERT INTO group_session_members(
                        group_session_id, agent_id, role, sequence, permission, context_id
                    ) VALUES (?,?,?,?,?,?)
                    """,
                    (
                        group_session_id, row["agent_id"], row["role"], int(row["sequence"]),
                        row.get("permission", "{}"), row["context_id"],
                    ),
                )

    def snapshot_members(self, group_session_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM group_session_members WHERE group_session_id=? ORDER BY sequence ASC",
            (group_session_id,),
        )
        return [
            {
                "agent_id": r["agent_id"], "role": r["role"],
                "sequence": int(r["sequence"]), "permission": r["permission"],
                "context_id": r["context_id"],
            }
            for r in rows
        ]

    def set_run_state(
        self, group_session_id: str, state: str, *, current_round: int = 0,
        next_member: str | None = None, pending_turn_id: str | None = None,
    ) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO group_run_state(
                    group_session_id, state, current_round, next_member, pending_turn_id, version, updated_at
                ) VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(group_session_id) DO UPDATE SET state=excluded.state,
                    current_round=excluded.current_round, next_member=excluded.next_member,
                    pending_turn_id=excluded.pending_turn_id, version=group_run_state.version+1,
                    updated_at=excluded.updated_at
                """,
                (group_session_id, state, max(0, int(current_round)), next_member,
                 pending_turn_id, 1, utc_now()),
            )

    def get_run_state(self, group_session_id: str) -> dict[str, Any] | None:
        row = self.db.query_one(
            "SELECT * FROM group_run_state WHERE group_session_id=?", (group_session_id,)
        )
        if row is None:
            return None
        return {
            "group_session_id": row["group_session_id"], "state": row["state"],
            "current_round": int(row["current_round"]),
            "next_member": row["next_member"], "pending_turn_id": row["pending_turn_id"],
            "version": int(row["version"]),
        }


    def get(self, group_id: str):
        row = self.db.query_one("SELECT * FROM agent_groups WHERE id=?", (group_id,))
        return _agent_group(row) if row else None

    def list(self, *, status: str | None = None) -> list:
        sql = "SELECT * FROM agent_groups"
        params = []
        if status:
            sql += " WHERE status=?"
            params.append(status)
        sql += " ORDER BY created_at DESC"
        return [_agent_group(r) for r in self.db.query(sql, params)]

    def update(self, group) -> object:
        self.db.execute(
            """
            UPDATE agent_groups SET name=?, objective=?, status=?, workspace_path=?, repo_root=?, repo_required=?,
                speak_policy=?, handoff=?, max_rounds=?, auto_relay=?, collaboration_id=?, task_id=?,
                ended_reason=?, round_no=?, verdict=?, verdict_reason=?, retry_limit=?, retry_count=?,
                updated_at=? WHERE id=?
            """,
            (
                group.name, group.objective, group.status, group.workspace_path,
                getattr(group, "repo_root", None), 1 if getattr(group, "repo_required", False) else 0,
                group.speak_policy, group.handoff, max(0, int(group.max_rounds)), 1 if group.auto_relay else 0,
                group.collaboration_id, group.task_id, group.ended_reason,
                max(0, int(getattr(group, "round_no", 0) or 0)),
                getattr(group, "verdict", None),
                getattr(group, "verdict_reason", None),
                max(0, int(getattr(group, "retry_limit", 5) or 0)),
                max(0, int(getattr(group, "retry_count", 0) or 0)),
                utc_now(), group.id,
            ),
        )
        group.updated_at = utc_now()
        return group

    def terminate(
        self,
        group_id: str,
        *,
        status: str,
        reason: str,
        collaboration_status: str,
        task_status: str,
        cancel_deliveries: bool = True,
    ) -> dict[str, Any] | None:
        """群组终态的唯一事务写入口（A01）。

        群组、载体协作、关联 Task 与待执行投递必须在同一事务里一起收尾：
        只写 ``agent_groups`` 会留下 ``collaboration=running / task=running``
        的孤儿运行态（重试耗尽复现），而"验收通过"复用"用户停止"又会把
        正常完成写成 ``task=cancelled``。

        幂等与并发：``WHERE status NOT IN (终态)`` 保证重复命令不二次写；
        完成与停止并发时，先落库者定终态，后到者不改写（终态不回退）。
        返回 ``changed=False`` 表示已是终态，调用方只补做内存态收尾。
        """
        terminal = ("stopped", "ended", "archived")
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM agent_groups WHERE id=?", (group_id,)).fetchone()
            if row is None:
                return None
            collab_id = row["collaboration_id"]
            task_id = row["task_id"]
            members = [
                r["session_id"]
                for r in conn.execute(
                    "SELECT session_id FROM group_members WHERE group_id=? ORDER BY speak_order ASC",
                    (group_id,),
                ).fetchall()
            ]
            if row["status"] in terminal:
                return {
                    "changed": False,
                    "group_id": group_id,
                    "group_status": row["status"],
                    "collaboration_id": collab_id,
                    "task_id": task_id,
                    "members": members,
                    "cancelled_delivery_ids": [],
                }

            now = utc_now()
            cur = conn.execute(
                """
                UPDATE agent_groups SET status=?, ended_reason=?, auto_relay=0, updated_at=?
                WHERE id=? AND status NOT IN ('stopped','ended','archived')
                """,
                (status, reason, now, group_id),
            )
            if cur.rowcount == 0:
                # 并发下别的写入者已经定过终态：本次不改写。
                fresh = conn.execute(
                    "SELECT status FROM agent_groups WHERE id=?", (group_id,)
                ).fetchone()
                return {
                    "changed": False,
                    "group_id": group_id,
                    "group_status": fresh["status"] if fresh else status,
                    "collaboration_id": collab_id,
                    "task_id": task_id,
                    "members": members,
                    "cancelled_delivery_ids": [],
                }

            if collab_id:
                conn.execute(
                    """
                    UPDATE collaborations SET status=?, ended_reason=COALESCE(?, ended_reason), updated_at=?
                    WHERE id=? AND status IN ('running','paused')
                    """,
                    (collaboration_status, reason, now, collab_id),
                )
            if task_id:
                conn.execute(
                    """
                    UPDATE tasks SET status=?, started_at=COALESCE(started_at, ?),
                        finished_at=?, updated_at=?
                    WHERE id=? AND finished_at IS NULL
                    """,
                    (task_status, now, now, now, task_id),
                )

            cancelled: list[str] = []
            if collab_id and cancel_deliveries:
                pending = conn.execute(
                    "SELECT id FROM deliveries WHERE collaboration_id=? AND status IN ('queued','claimed')",
                    (collab_id,),
                ).fetchall()
                cancelled = [r["id"] for r in pending]
                conn.execute(
                    """
                    UPDATE deliveries SET status='failed', completed_at=?, error=?
                    WHERE collaboration_id=? AND status IN ('queued','claimed')
                    """,
                    (now, reason, collab_id),
                )
            # A08：群组终态事件与上面的业务状态同事务落库；提交后由运行时分发。
            conn.execute(
                """
                INSERT OR IGNORE INTO event_outbox(
                    id, event_id, kind, session_id, task_id, turn_id,
                    collaboration_id, group_id, status, payload_json, created_at
                ) VALUES (?,?,?,?,?,?,?,?, 'pending', ?, ?)
                """,
                (
                    new_id("obx"), new_id("evt"), "group", None, task_id, None,
                    collab_id, group_id, json.dumps(
                        {"status": status, "reason": reason}, ensure_ascii=False,
                    ), now,
                ),
            )
        return {
            "changed": True,
            "group_id": group_id,
            "group_status": status,
            "collaboration_id": collab_id,
            "task_id": task_id,
            "members": members,
            "cancelled_delivery_ids": cancelled,
        }

    def get_member_policy(self, group_id: str, session_id: str) -> dict[str, Any] | None:
        """群组范围内人工定义的成员工具执行能力（26）。"""
        row = self.db.query_one(
            "SELECT permissions_json, allow_json, deny_json, stage_roles_json, expires_at "
            "FROM group_member_policy WHERE group_id=? AND session_id=?",
            (group_id, session_id),
        )
        if row is None:
            return None
        return {
            "permissions": _loads(row["permissions_json"], {}),
            "allow": _loads(row["allow_json"], []),
            "deny": _loads(row["deny_json"], []),
            "stage_roles": _loads(row["stage_roles_json"], {}),
            "expires_at": row["expires_at"],
        }

    def set_member_policy(
        self,
        group_id: str,
        session_id: str,
        *,
        permissions: dict[str, Any] | None = None,
        allow: list[str] | None = None,
        deny: list[str] | None = None,
        stage_roles: dict[str, Any] | None = None,
        expires_at: str | None = None,
    ) -> None:
        current = self.get_member_policy(group_id, session_id) or {}
        merged_perms = dict(current.get("permissions") or {})
        if permissions is not None:
            merged_perms.update({str(k): bool(v) for k, v in permissions.items()})
        # allow/deny 是白名单语义：保存时合并去重，不是覆盖。
        base_allow = [str(item) for item in (current.get("allow") or [])]
        base_deny = [str(item) for item in (current.get("deny") or [])]
        for item in (allow or []):
            value = str(item)
            if value not in base_allow:
                base_allow.append(value)
        for item in (deny or []):
            value = str(item)
            if value not in base_deny:
                base_deny.append(value)
        merged_allow, merged_deny = base_allow, base_deny
        merged_roles = dict(current.get("stage_roles") or {})
        if stage_roles is not None:
            merged_roles.update({str(k): v for k, v in stage_roles.items()})
        now = utc_now()
        self.db.run_transaction(
            lambda conn: conn.execute(
                """
                INSERT INTO group_member_policy(
                    group_id, session_id, permissions_json, allow_json, deny_json,
                    stage_roles_json, expires_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(group_id, session_id) DO UPDATE SET
                    permissions_json=excluded.permissions_json,
                    allow_json=excluded.allow_json, deny_json=excluded.deny_json,
                    stage_roles_json=excluded.stage_roles_json,
                    expires_at=excluded.expires_at, updated_at=excluded.updated_at
                """,
                (
                    group_id, session_id,
                    _dumps(merged_perms), _dumps(merged_allow), _dumps(merged_deny),
                    _dumps(merged_roles), expires_at, now,
                ),
            )
        )

    def member_intents(self, group_id: str) -> dict[str, Any]:
        """人工定义的成员分工（26；支持 legacy 字符串与结构化意图对象）。"""
        row = self.db.query_one(
            "SELECT member_intents_json FROM agent_groups WHERE id=?", (group_id,)
        )
        if row is None:
            return {}
        return _loads(row["member_intents_json"], {}) if "member_intents_json" in row.keys() else {}

    def set_member_intents(self, group_id: str, intents: dict[str, Any]) -> None:
        self.db.run_transaction(
            lambda conn: conn.execute(
                "UPDATE agent_groups SET member_intents_json=?, updated_at=? WHERE id=?",
                (_dumps({str(k): v for k, v in intents.items()}), utc_now(), group_id),
            )
        )

    # ---- 结构化意图信号（Migration 28 / 29） ------------------------------
    # scope='group'：群组成员（group_id 为群组 id）；scope='collab'：独立 relay
    # 协作成员（group_id 列复用为协作 id）。两类信号查询严格按 scope 隔离。
    def add_intent_signal(
        self,
        *,
        group_id: str,
        session_id: str,
        turn_id: str | None,
        kind: str,
        reason: str = "",
        details: Any = None,
        scope: str = "group",
    ) -> dict[str, Any]:
        signal_id = new_id("gis")
        created_at = utc_now()
        details_payload = details if isinstance(details, dict) else ({"text": str(details)} if details else {})
        self.db.run_transaction(
            lambda conn: conn.execute(
                """
                INSERT INTO group_intent_signals(
                    id, group_id, session_id, turn_id, kind, reason,
                    details_json, status, created_at, scope
                ) VALUES (?,?,?,?,?,?,?,'open',?,?)
                """,
                (
                    signal_id, group_id, session_id, turn_id, kind, reason or "",
                    _dumps(details_payload), created_at, scope,
                ),
            )
        )
        return {
            "id": signal_id, "group_id": group_id, "scope": scope,
            "session_id": session_id, "turn_id": turn_id, "kind": kind,
            "reason": reason or "", "details": details_payload, "status": "open",
            "created_at": created_at, "resolved_at": None, "resolved_by": None,
        }

    def list_intent_signals(
        self,
        group_id: str,
        *,
        status: str | None = None,
        limit: int = 50,
        scope: str = "group",
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM group_intent_signals WHERE scope=? AND group_id=?"
        params: list[Any] = [scope, group_id]
        if status:
            sql += " AND status=?"
            params.append(status)
        sql += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
        params.append(max(1, int(limit)))
        return [_intent_signal_row(row) for row in self.db.query(sql, params)]

    def open_intent_signal(self, group_id: str, *, scope: str = "group") -> dict[str, Any] | None:
        rows = self.list_intent_signals(group_id, status="open", limit=1, scope=scope)
        return rows[0] if rows else None

    def resolve_intent_signals(
        self, group_id: str, *, resolved_by: str = "user", scope: str = "group",
    ) -> int:
        now = utc_now()
        with self.db.transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE group_intent_signals SET status='resolved', resolved_at=?, resolved_by=?
                WHERE scope=? AND group_id=? AND status='open'
                """,
                (now, resolved_by, scope, group_id),
            )
            return int(cursor.rowcount or 0)

    # ---- D-1 成员完成判据自报（Migration 30） ------------------------------
    def add_done_criteria_report(
        self,
        *,
        group_id: str,
        session_id: str,
        turn_id: str | None,
        satisfied: bool,
        evidence: str = "",
        round_no: int = 0,
    ) -> dict[str, Any]:
        report_id = new_id("gdcr")
        created_at = utc_now()
        self.db.run_transaction(
            lambda conn: conn.execute(
                """
                INSERT INTO group_done_criteria_reports(
                    id, group_id, session_id, turn_id, satisfied, evidence,
                    round_no, created_at
                ) VALUES (?,?,?,?,?,?,?,?)
                """,
                (
                    report_id, group_id, session_id, turn_id,
                    1 if satisfied else 0, evidence or "", int(round_no), created_at,
                ),
            )
        )
        return {
            "id": report_id, "group_id": group_id, "session_id": session_id,
            "turn_id": turn_id, "satisfied": bool(satisfied),
            "evidence": evidence or "", "round_no": int(round_no),
            "created_at": created_at,
        }

    def latest_done_criteria_reports(
        self, group_id: str, *, round_no: int | None = None,
    ) -> list[dict[str, Any]]:
        """每位成员在该轮次（默认全部轮次）的最新一条自报。"""
        sql = "SELECT * FROM group_done_criteria_reports WHERE group_id=?"
        params: list[Any] = [group_id]
        if round_no is not None:
            sql += " AND round_no=?"
            params.append(int(round_no))
        sql += " ORDER BY created_at DESC, rowid DESC"
        latest: dict[str, dict[str, Any]] = {}
        for row in self.db.query(sql, params):
            session_id = str(row["session_id"])
            if session_id in latest:
                continue
            latest[session_id] = self._done_criteria_row(row)
        return list(latest.values())

    def list_done_criteria_reports(
        self, group_id: str, *, limit: int = 100,
    ) -> list[dict[str, Any]]:
        rows = self.db.query(
            """
            SELECT * FROM group_done_criteria_reports
            WHERE group_id=? ORDER BY created_at DESC, rowid DESC LIMIT ?
            """,
            (group_id, max(1, int(limit))),
        )
        return [self._done_criteria_row(row) for row in rows]

    @staticmethod
    def _done_criteria_row(row: Any) -> dict[str, Any]:
        return {
            "id": row["id"], "group_id": row["group_id"],
            "session_id": row["session_id"], "turn_id": row["turn_id"],
            "satisfied": bool(row["satisfied"]), "evidence": row["evidence"],
            "round_no": int(row["round_no"] or 0), "created_at": row["created_at"],
        }

    # ---- D-3 群组共享工作区写入声明（Migration 30） -------------------------
    def add_group_file_write(
        self,
        *,
        group_id: str,
        session_id: str,
        turn_id: str | None,
        tool: str,
        path: str,
        round_no: int = 0,
    ) -> dict[str, Any]:
        write_id = new_id("gfw")
        created_at = utc_now()
        self.db.run_transaction(
            lambda conn: conn.execute(
                """
                INSERT INTO group_file_writes(
                    id, group_id, session_id, turn_id, tool, path, round_no, created_at
                ) VALUES (?,?,?,?,?,?,?,?)
                """,
                (
                    write_id, group_id, session_id, turn_id, tool, path,
                    int(round_no), created_at,
                ),
            )
        )
        return {
            "id": write_id, "group_id": group_id, "session_id": session_id,
            "turn_id": turn_id, "tool": tool, "path": path,
            "round_no": int(round_no), "created_at": created_at,
        }

    def file_writes_for_turn(self, group_id: str, turn_id: str | None) -> list[dict[str, Any]]:
        if turn_id is None:
            return []
        rows = self.db.query(
            """
            SELECT * FROM group_file_writes
            WHERE group_id=? AND turn_id=?
            ORDER BY created_at ASC, rowid ASC
            """,
            (group_id, turn_id),
        )
        return [
            {
                "id": r["id"], "session_id": r["session_id"], "turn_id": r["turn_id"],
                "tool": r["tool"], "path": r["path"],
                "round_no": int(r["round_no"] or 0), "created_at": r["created_at"],
            }
            for r in rows
        ]

    def conflicting_group_file_writes(
        self, group_id: str, *, path: str, round_no: int, exclude_session_id: str,
    ) -> list[dict[str, Any]]:
        """同一群组、同一轮次内其他成员对同一相对路径的最近一次写入。"""
        rows = self.db.query(
            """
            SELECT * FROM group_file_writes
            WHERE group_id=? AND round_no=? AND path=? AND session_id<>?
            ORDER BY created_at DESC, rowid DESC LIMIT 20
            """,
            (group_id, int(round_no), path, exclude_session_id),
        )
        latest: dict[str, dict[str, Any]] = {}
        for row in rows:
            sid = str(row["session_id"])
            if sid in latest:
                continue
            latest[sid] = {
                "id": row["id"], "session_id": sid, "turn_id": row["turn_id"],
                "tool": row["tool"], "path": row["path"],
                "round_no": int(row["round_no"] or 0), "created_at": row["created_at"],
            }
        return list(latest.values())

    def delete(self, group_id: str) -> None:
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM group_review_reports WHERE group_id=?", (group_id,))
            conn.execute("DELETE FROM group_review_rounds WHERE group_id=?", (group_id,))
            conn.execute("DELETE FROM group_members WHERE group_id=?", (group_id,))
            conn.execute("DELETE FROM agent_groups WHERE id=?", (group_id,))

    def routes(self, group_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM group_routes WHERE group_id=? ORDER BY created_at ASC",
            (group_id,),
        )
        return [
            {
                "id": row["id"],
                "source_session_id": row["source_session_id"],
                "target_session_id": row["target_session_id"],
                "direction": row["direction"],
                "header_text": row["header_text"],
                "footer_text": row["footer_text"],
            }
            for row in rows
        ]

    def route_for_source(self, group_id: str, source_session_id: str) -> dict[str, Any] | None:
        row = self.db.query_one(
            """
            SELECT * FROM group_routes
            WHERE group_id=? AND (
                source_session_id=? OR (direction='two_way' AND target_session_id=?)
            )
            ORDER BY created_at ASC LIMIT 1
            """,
            (group_id, source_session_id, source_session_id),
        )
        if row is None:
            return None
        reverse = row["target_session_id"] == source_session_id
        return {
            "id": row["id"],
            "source_session_id": source_session_id,
            "target_session_id": row["source_session_id"] if reverse else row["target_session_id"],
            "direction": row["direction"],
            "header_text": row["header_text"],
            "footer_text": row["footer_text"],
        }

    def replace_routes(self, group_id: str, routes: list[dict[str, Any]]) -> None:
        now = utc_now()
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM group_routes WHERE group_id=?", (group_id,))
            for route in routes:
                conn.execute(
                    """
                    INSERT INTO group_routes(
                        id, group_id, source_session_id, target_session_id, direction,
                        header_text, footer_text, created_at, updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        new_id("groute"), group_id, route["source_session_id"],
                        route["target_session_id"], route["direction"],
                        route.get("header_text", ""), route.get("footer_text", ""),
                        now, now,
                    ),
                )

    def remove_routes_for_member(self, group_id: str, session_id: str) -> None:
        self.db.execute(
            """
            DELETE FROM group_routes
            WHERE group_id=? AND (source_session_id=? OR target_session_id=?)
            """,
            (group_id, session_id, session_id),
        )

    def add_member(
        self, group_id: str, session_id: str, role: str, speak_order: int,
        agent_id: str | None = None,
    ) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO group_members(group_id, session_id, role, speak_order, joined_at, agent_id)
                VALUES (?,?,?,?,?,?)
                ON CONFLICT(group_id, session_id) DO UPDATE SET role=excluded.role,
                    speak_order=excluded.speak_order, agent_id=COALESCE(excluded.agent_id, group_members.agent_id)
                """,
                (group_id, session_id, role, max(0, int(speak_order)), utc_now(), agent_id),
            )

    # ---- 群组会话（V3：一次具体协作） --------------------------------------
    def create_group_session(self, session: GroupSession) -> GroupSession:
        now = utc_now()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO group_sessions(
                    id, group_id, title, objective, workspace_path, status, round_no,
                    max_rounds, budget_policy_id, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    session.id, session.group_id, session.title, session.objective,
                    session.workspace_path, session.status, max(0, int(session.round_no)),
                    max(0, int(session.max_rounds)), session.budget_policy_id, now, now,
                ),
            )
        session.created_at = now
        session.updated_at = now
        return session

    def get_group_session(self, group_session_id: str):
        row = self.db.query_one("SELECT * FROM group_sessions WHERE id=?", (group_session_id,))
        return _group_session(row) if row else None

    def list_group_sessions(self, group_id: str) -> list:
        rows = self.db.query(
            "SELECT * FROM group_sessions WHERE group_id=? ORDER BY created_at DESC",
            (group_id,),
        )
        return [_group_session(r) for r in rows]

    def remove_member(self, group_id: str, session_id: str) -> None:
        self.db.execute(
            "DELETE FROM group_members WHERE group_id=? AND session_id=?", (group_id, session_id)
        )

    def members(self, group_id: str) -> list:
        rows = self.db.query(
            "SELECT * FROM group_members WHERE group_id=? ORDER BY speak_order ASC, joined_at ASC",
            (group_id,),
        )
        return [_group_member(r) for r in rows]

    def member_session_ids(self, group_id: str) -> list[str]:
        return [m.session_id for m in self.members(group_id)]

    def reorder(self, group_id: str, ordered_session_ids: list[str]) -> None:
        with self.db.transaction() as conn:
            for index, session_id in enumerate(ordered_session_ids):
                conn.execute(
                    "UPDATE group_members SET speak_order=? WHERE group_id=? AND session_id=?",
                    (index, group_id, session_id),
                )

    # ---- 人工插话（G3） -------------------------------------------------
    def add_interjection(self, item) -> object:
        import json as _json

        self.db.execute(
            """
            INSERT INTO group_interjections(
                id, group_id, message_id, sender_id, content, mention_session_ids,
                mode, status, created_at
            ) VALUES (?,?,?,?,?,?,?,?,?)
            """,
            (
                item.id, item.group_id, item.message_id, item.sender_id, item.content,
                _json.dumps(list(item.mention_session_ids), ensure_ascii=False),
                item.mode, item.status, item.created_at,
            ),
        )
        return item

    def pending_interjections(self, group_id: str, *, limit: int = 20) -> list:
        rows = self.db.query(
            """
            SELECT * FROM group_interjections
            WHERE group_id=? AND status='pending'
            ORDER BY created_at ASC LIMIT ?
            """,
            (group_id, max(1, int(limit))),
        )
        return [_group_interjection(r) for r in rows]

    def mark_interjection_handled(self, interjection_id: str) -> None:
        self.db.execute(
            "UPDATE group_interjections SET status='handled', handled_at=? WHERE id=?",
            (utc_now(), interjection_id),
        )


def _intent_signal_row(row) -> dict[str, Any]:
    return {
        "id": row["id"], "group_id": row["group_id"],
        "scope": row["scope"] if "scope" in row.keys() else "group",
        "session_id": row["session_id"],
        "turn_id": row["turn_id"], "kind": row["kind"], "reason": row["reason"] or "",
        "details": _loads(row["details_json"], {}), "status": row["status"],
        "created_at": row["created_at"], "resolved_at": row["resolved_at"],
        "resolved_by": row["resolved_by"],
    }


def _agent_group(row):
    from agent_workbench.domain.entities import AgentGroup

    return AgentGroup(
        id=row["id"], name=row["name"], objective=row["objective"] or "", status=row["status"],
        workspace_path=row["workspace_path"],
        repo_root=row["repo_root"] if "repo_root" in row.keys() else None,
        repo_required=bool(row["repo_required"]) if "repo_required" in row.keys() else False,
        speak_policy=row["speak_policy"],
        handoff=row["handoff"] if "handoff" in row.keys() else "task",
        max_rounds=int(row["max_rounds"] or 0), auto_relay=bool(row["auto_relay"]),
        collaboration_id=row["collaboration_id"], task_id=row["task_id"],
        ended_reason=row["ended_reason"], created_at=row["created_at"], updated_at=row["updated_at"],
        round_no=int(row["round_no"] or 0) if "round_no" in row.keys() else 0,
        verdict=row["verdict"] if "verdict" in row.keys() else None,
        verdict_reason=row["verdict_reason"] if "verdict_reason" in row.keys() else None,
        retry_limit=int(row["retry_limit"] or 0) if "retry_limit" in row.keys() else 5,
        retry_count=int(row["retry_count"] or 0) if "retry_count" in row.keys() else 0,
    )


def _group_interjection(row):
    import json as _json

    from agent_workbench.domain.entities import GroupInterjection

    raw = row["mention_session_ids"]
    try:
        mentions = tuple(_json.loads(raw)) if raw else ()
    except Exception:  # noqa: BLE001
        mentions = ()
    return GroupInterjection(
        id=row["id"],
        group_id=row["group_id"],
        sender_id=row["sender_id"],
        content=row["content"],
        message_id=row["message_id"],
        mention_session_ids=mentions,
        mode=row["mode"],
        status=row["status"],
        created_at=row["created_at"],
        handled_at=row["handled_at"],
    )


def _group_member(row):
    from agent_workbench.domain.entities import GroupMember

    return GroupMember(
        group_id=row["group_id"],
        agent_id=row["agent_id"] if "agent_id" in row.keys() and row["agent_id"] else None,
        session_id=row["session_id"],
        role=row["role"] or "member",
        speak_order=int(row["speak_order"] or 0), joined_at=row["joined_at"],
    )


def _group_session(row: sqlite3.Row):
    from agent_workbench.domain.entities import GroupSession

    return GroupSession(
        id=row["id"], group_id=row["group_id"], title=row["title"],
        objective=row["objective"], workspace_path=row["workspace_path"],
        status=row["status"], round_no=int(row["round_no"] or 0),
        max_rounds=int(row["max_rounds"] or 0), budget_policy_id=row["budget_policy_id"],
        created_at=row["created_at"], updated_at=row["updated_at"],
    )


class SdkBindingRepository:
    """SDK 原生会话绑定（G07）：native id 按 context 隔离。"""

    def __init__(self, db: Database):
        self.db = db

    def bind(
        self, context_id: str, session_id: str, adapter_id: str, native_session_id: str,
    ) -> dict[str, Any]:
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO sdk_bindings(id, context_id, session_id, adapter_id, native_session_id, created_at)
                VALUES (?,?,?,?,?,?)
                ON CONFLICT(context_id, adapter_id) DO UPDATE SET native_session_id=excluded.native_session_id
                """,
                (new_id("sdb"), context_id, session_id, adapter_id, native_session_id, utc_now()),
            )
        return self.get(context_id, adapter_id) or {}

    def get(self, context_id: str, adapter_id: str) -> dict[str, Any] | None:
        row = self.db.query_one(
            "SELECT * FROM sdk_bindings WHERE context_id=? AND adapter_id=?",
            (context_id, adapter_id),
        )
        if row is None:
            return None
        return {
            "id": row["id"], "context_id": row["context_id"],
            "session_id": row["session_id"], "adapter_id": row["adapter_id"],
            "native_session_id": row["native_session_id"],
        }


class OutboxRepository:
    """A08：事务事件箱。业务状态与事件在同一事务落库，提交后分发。

    写入必须传入调用方已经打开的连接（``conn``），否则就失去"同事务"的意义。
    """

    def __init__(self, db: Database):
        self.db = db

    def append(
        self,
        conn,
        *,
        event_id: str,
        kind: str,
        payload: dict[str, Any] | None = None,
        session_id: str | None = None,
        task_id: str | None = None,
        turn_id: str | None = None,
        collaboration_id: str | None = None,
        group_id: str | None = None,
        idempotency_key: str | None = None,
        effect_type: str = "event",
    ) -> str:
        now = utc_now()
        conn.execute(
            """
            INSERT OR IGNORE INTO event_outbox(
                id, event_id, kind, session_id, task_id, turn_id,
                collaboration_id, group_id, status, payload_json, created_at,
                idempotency_key, effect_type, attempts, available_at
            ) VALUES (?,?,?,?,?,?,?,?, 'pending', ?, ?, ?, ?, 0, ?)
            """,
            (
                new_id("obx"), event_id, kind, session_id, task_id, turn_id,
                collaboration_id, group_id,
                json.dumps(payload or {}, ensure_ascii=False), now,
                idempotency_key, effect_type, now,
            ),
        )
        return event_id

    def claim_batch(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM event_outbox WHERE status='pending' AND effect_type='event' "
                "ORDER BY created_at ASC, rowid ASC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
            ids = [row["id"] for row in rows]
            if ids:
                placeholders = ",".join("?" for _ in ids)
                conn.execute(
                    f"UPDATE event_outbox SET status='publishing' WHERE id IN ({placeholders})",
                    tuple(ids),
                )
        return [
            {
                "id": row["id"], "event_id": row["event_id"], "kind": row["kind"],
                "session_id": row["session_id"], "task_id": row["task_id"],
                "turn_id": row["turn_id"], "collaboration_id": row["collaboration_id"],
                "group_id": row["group_id"],
                "payload": json.loads(row["payload_json"] or "{}"),
            }
            for row in rows
        ]

    def mark_published(self, ids: list[str]) -> None:
        if not ids:
            return
        placeholders = ",".join("?" for _ in ids)
        self.db.execute(
            f"UPDATE event_outbox SET status='published', published_at=? WHERE id IN ({placeholders})",
            (utc_now(), *ids),
        )

    def requeue_publishing(self) -> int:
        """Requeue expired leases and legacy publishing rows after a crash."""
        now = utc_now()
        return self.db.execute_count(
            """
            UPDATE event_outbox
               SET status='pending', lease_owner='', lease_expires_at=NULL,
                   available_at=?
             WHERE status='publishing'
               AND (lease_expires_at IS NULL OR lease_expires_at < ?)
            """,
            (now, now),
        )

    def claim_due_by_kinds(
        self,
        kinds: Iterable[str],
        *,
        limit: int = 50,
        lease_owner: str = "runtime",
        lease_seconds: float = 60.0,
    ) -> list[dict[str, Any]]:
        """Claim due effect rows with a renewable crash-recovery lease."""
        kind_list = [str(k) for k in kinds]
        if not kind_list:
            return []
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        lease_until = (now_dt + timedelta(seconds=max(1.0, lease_seconds))).isoformat()
        placeholders = ",".join("?" for _ in kind_list)
        with self.db.transaction() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM event_outbox
                 WHERE kind IN ({placeholders})
                   AND status IN ('pending','retry')
                   AND (available_at IS NULL OR available_at <= ?)
                 ORDER BY created_at ASC, rowid ASC
                 LIMIT ?
                """,
                (*kind_list, now, max(1, int(limit))),
            ).fetchall()
            claimed: list[dict[str, Any]] = []
            for row in rows:
                conn.execute(
                    """
                    UPDATE event_outbox
                       SET status='publishing', attempts=attempts+1,
                           lease_owner=?, lease_expires_at=?, available_at=?
                     WHERE id=? AND status IN ('pending','retry')
                    """,
                    (lease_owner, lease_until, now, row["id"]),
                )
                fresh = conn.execute(
                    "SELECT * FROM event_outbox WHERE id=?", (row["id"],),
                ).fetchone()
                if fresh is not None:
                    item = dict(fresh)
                    item["payload"] = json.loads(item.pop("payload_json") or "{}")
                    claimed.append(item)
            return claimed

    def mark_effect_published(self, outbox_id: str) -> None:
        now = utc_now()
        self.db.execute_count(
            """
            UPDATE event_outbox
               SET status='published', published_at=?, lease_owner='',
                   lease_expires_at=NULL, last_error=''
             WHERE id=?
            """,
            (now, outbox_id),
        )

    def mark_effect_retry(
        self, outbox_id: str, error: str, *, retry_after_s: float = 5.0, dead: bool = False,
    ) -> None:
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        available = (now_dt + timedelta(seconds=max(0.0, retry_after_s))).isoformat()
        status = "dead" if dead else "retry"
        self.db.execute_count(
            """
            UPDATE event_outbox
               SET status=?, last_error=?, available_at=?, lease_owner='',
                   lease_expires_at=NULL
             WHERE id=?
            """,
            (status, str(error or "")[:2000], available, outbox_id),
        )

    def pending_count(self) -> int:
        row = self.db.query_one(
            "SELECT COUNT(*) AS n FROM event_outbox WHERE status IN ('pending','publishing')"
        )
        return int(row["n"]) if row else 0


class GroupReviewRoundRepository:
    """Durable dual-review round/report audit rows."""

    def __init__(self, db: Database):
        self.db = db

    def create_round(self, *, group_id: str, task_id: str, round_no: int,
                     worker_session_id: str | None, worker_turn_id: str | None,
                     evidence: dict[str, Any]) -> dict[str, Any]:
        now = utc_now()
        round_id = new_id("grr")
        self.db.execute(
            """
            INSERT INTO group_review_rounds(
                id, group_id, task_id, round_no, worker_session_id, worker_turn_id,
                evidence_hash, evidence_json, decision, decision_json, status,
                error, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                round_id, group_id, task_id, int(round_no or 0), worker_session_id,
                worker_turn_id, str(evidence.get("evidence_hash") or ""),
                _dumps(evidence), "pending", "{}", "pending", "", now, now,
            ),
        )
        return self.get_round(round_id)

    def get_round(self, round_id: str) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM group_review_rounds WHERE id=?", (round_id,))
        return self._round(row) if row else None

    def latest_round(self, group_id: str, round_no: int) -> dict[str, Any] | None:
        row = self.db.query_one(
            """
            SELECT * FROM group_review_rounds
            WHERE group_id=? AND round_no=?
            ORDER BY created_at DESC, rowid DESC LIMIT 1
            """,
            (group_id, int(round_no or 0)),
        )
        return self._round(row) if row else None

    def complete_round(self, round_id: str, *, decision: str, decision_json: dict[str, Any],
                       status: str, error: str = "") -> None:
        now = utc_now()
        self.db.execute(
            """
            UPDATE group_review_rounds
            SET decision=?, decision_json=?, status=?, error=?, updated_at=?
            WHERE id=?
            """,
            (decision, _dumps(decision_json), status, str(error or "")[:2000], now, round_id),
        )

    def upsert_report(self, *, round_id: str, group_id: str, reviewer_slot: str,
                      reviewer_session_id: str | None, verdict: str,
                      findings: list[dict[str, Any]], summary: str, raw: dict[str, Any],
                      status: str, error: str = "") -> None:
        now = utc_now()
        report_id = new_id("grv")
        self.db.execute(
            """
            INSERT INTO group_review_reports(
                id, round_id, group_id, reviewer_slot, reviewer_session_id,
                verdict, findings_json, summary, raw_json, error, status, created_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(round_id, reviewer_slot) DO UPDATE SET
                reviewer_session_id=excluded.reviewer_session_id,
                verdict=excluded.verdict, findings_json=excluded.findings_json,
                summary=excluded.summary, raw_json=excluded.raw_json,
                error=excluded.error, status=excluded.status
            """,
            (
                report_id, round_id, group_id, reviewer_slot, reviewer_session_id,
                verdict, _dumps(findings), str(summary or ""), _dumps(raw),
                str(error or "")[:2000], status, now,
            ),
        )

    def reports(self, round_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM group_review_reports WHERE round_id=? ORDER BY reviewer_slot ASC",
            (round_id,),
        )
        return [self._report(row) for row in rows]

    def list_rounds(self, group_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
        limit = max(1, min(100, int(limit or 20)))
        rows = self.db.query(
            """
            SELECT * FROM group_review_rounds
            WHERE group_id=?
            ORDER BY created_at DESC, rowid DESC LIMIT ?
            """,
            (group_id, limit),
        )
        rounds = [self._round(row) for row in rows]
        for item in rounds:
            item["reports"] = self.reports(item["id"])
        return rounds

    def latest_rounds(self, group_id: str) -> dict[int, dict[str, Any]]:
        return {int(item["round_no"]): item for item in self.list_rounds(group_id, limit=100)}

    def _round(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"], "group_id": row["group_id"], "task_id": row["task_id"],
            "round_no": int(row["round_no"]), "worker_session_id": row["worker_session_id"],
            "worker_turn_id": row["worker_turn_id"], "evidence_hash": row["evidence_hash"],
            "evidence": _loads(row["evidence_json"], {}), "decision": row["decision"],
            "decision_json": _loads(row["decision_json"], {}),
            "status": row["status"], "error": row["error"],
            "created_at": row["created_at"], "updated_at": row["updated_at"],
        }

    def _report(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"], "round_id": row["round_id"], "group_id": row["group_id"],
            "reviewer_slot": row["reviewer_slot"], "reviewer_session_id": row["reviewer_session_id"],
            "verdict": row["verdict"], "findings": _loads(row["findings_json"], []),
            "summary": row["summary"], "raw": _loads(row["raw_json"], {}),
            "error": row["error"], "status": row["status"], "created_at": row["created_at"],
        }


class Repository:
    """Facade used by application/runtime; sections mirror the schema."""

    def __init__(self, db: Database):
        self.db = db
        self.models = ModelConfigRepository(db)
        self.secrets = SecretRepository(db)
        self.agents = AgentRepository(db)
        self.sessions = SessionRepository(db)
        self.permissions = PermissionRepository(db)
        self.turns = TurnRepository(db)
        self.messages = MessageRepository(db)
        self.tool_calls = ToolCallRepository(db)
        self.collaborations = CollaborationRepository(db)
        self.collab_edges = CollaborationEdgeRepository(db)
        self.deliveries = DeliveryRepository(db)
        self.groups = AgentGroupRepository(db)
        self.group_reviews = GroupReviewRoundRepository(db)
        self.outbox = OutboxRepository(db)
        self.tasks = TaskRepository(db)
        self.budget = BudgetRepository(db)
        self.recovery = RecoveryRepository(db)
        self.external_effects = ExternalEffectRepository(db)
        self.execution_events = ExecutionEventRepository(db)
        self.events = SessionEventRepository(db)
        self.subscriptions = SubscriptionRepository(db)
        self.inbox = InboxRepository(db)
        self.settings = SettingsRepository(db)
        self.memory = MemoryRepository(db)
        self.turn_errors = TurnErrorRepository(db)
        self.harness = HarnessRepository(db)
        self.sdk_bindings = SdkBindingRepository(db)
        self.session_deletions = SessionDeletionRepository(db)
        from agent_workbench.storage.task_planning_repo import TaskPlanningRepository

        self.planning = TaskPlanningRepository(db)

