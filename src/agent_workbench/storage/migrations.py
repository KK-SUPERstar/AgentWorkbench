from __future__ import annotations

from dataclasses import dataclass

from agent_workbench.storage.database import Database

MIGRATIONS: list[tuple[int, str]] = [
    (
        1,
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS secrets (
            id TEXT PRIMARY KEY,
            ciphertext BLOB NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS model_configs (
            id TEXT PRIMARY KEY,
            display_name TEXT NOT NULL,
            provider TEXT NOT NULL,
            base_url TEXT NOT NULL DEFAULT '',
            model_id TEXT NOT NULL,
            credential_ref TEXT,
            context_limit INTEGER NOT NULL DEFAULT 128000,
            max_output INTEGER NOT NULL DEFAULT 8192,
            timeout_s REAL NOT NULL DEFAULT 180,
            params_json TEXT NOT NULL DEFAULT '{}',
            capabilities_json TEXT NOT NULL DEFAULT '{}',
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            model_config_id TEXT NOT NULL REFERENCES model_configs(id) ON DELETE RESTRICT,
            model_snapshot_json TEXT NOT NULL,
            workspace_path TEXT,
            system_prompt TEXT NOT NULL DEFAULT '',
            permissions_json TEXT NOT NULL DEFAULT '{"read":true,"write":false,"terminal":false,"dangerous":false}',
            memory_enabled INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'idle',
            archived INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_sessions_model ON sessions(model_config_id);
        CREATE INDEX IF NOT EXISTS idx_sessions_archived ON sessions(archived, updated_at);

        CREATE TABLE IF NOT EXISTS turns (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
            seq INTEGER NOT NULL,
            trigger TEXT NOT NULL,
            collaboration_id TEXT,
            source_delivery_id TEXT,
            status TEXT NOT NULL DEFAULT 'queued',
            error TEXT,
            usage_json TEXT,
            started_at TEXT,
            finished_at TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(session_id, seq)
        );
        CREATE INDEX IF NOT EXISTS idx_turns_session ON turns(session_id, seq);

        CREATE TABLE IF NOT EXISTS messages (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
            turn_id TEXT REFERENCES turns(id) ON DELETE SET NULL,
            seq INTEGER NOT NULL,
            role TEXT NOT NULL,
            kind TEXT NOT NULL,
            content TEXT NOT NULL DEFAULT '',
            metadata_json TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(session_id, seq)
        );
        CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, seq);

        CREATE TABLE IF NOT EXISTS tool_calls (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
            turn_id TEXT REFERENCES turns(id) ON DELETE SET NULL,
            call_id TEXT NOT NULL,
            tool_name TEXT NOT NULL,
            args_json TEXT,
            status TEXT NOT NULL DEFAULT 'running',
            stdout TEXT,
            stderr TEXT,
            exit_code INTEGER,
            result_text TEXT,
            error TEXT,
            duration_ms INTEGER,
            attachment_path TEXT,
            created_at TEXT NOT NULL,
            finished_at TEXT,
            UNIQUE(session_id, call_id)
        );
        CREATE INDEX IF NOT EXISTS idx_tool_calls_turn ON tool_calls(turn_id);

        CREATE TABLE IF NOT EXISTS collaborations (
            id TEXT PRIMARY KEY,
            mode TEXT NOT NULL,
            initiator_session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
            partner_session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
            direction TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'running',
            max_deliveries INTEGER NOT NULL DEFAULT 20,
            delivery_count INTEGER NOT NULL DEFAULT 0,
            initial_task TEXT,
            stop_condition TEXT,
            ended_reason TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_collaborations_status ON collaborations(status);

        CREATE TABLE IF NOT EXISTS deliveries (
            id TEXT PRIMARY KEY,
            collaboration_id TEXT NOT NULL REFERENCES collaborations(id) ON DELETE CASCADE,
            sender_session_id TEXT NOT NULL,
            recipient_session_id TEXT NOT NULL,
            source_turn_id TEXT,
            causation_id TEXT,
            body TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued',
            attempt_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            claimed_at TEXT,
            completed_at TEXT,
            error TEXT,
            UNIQUE(collaboration_id, source_turn_id, recipient_session_id)
        );
        CREATE INDEX IF NOT EXISTS idx_deliveries_recipient ON deliveries(recipient_session_id, status, created_at);

        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        """,
    ),
    (
        2,
        """
        ALTER TABLE sessions ADD COLUMN adapter_type TEXT NOT NULL DEFAULT 'pydantic_ai';

        CREATE TABLE IF NOT EXISTS collaboration_members (
            collaboration_id TEXT NOT NULL REFERENCES collaborations(id) ON DELETE CASCADE,
            session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
            role TEXT NOT NULL DEFAULT 'member',
            created_at TEXT NOT NULL,
            PRIMARY KEY (collaboration_id, session_id)
        );

        CREATE TABLE IF NOT EXISTS collaboration_edges (
            id TEXT PRIMARY KEY,
            collaboration_id TEXT NOT NULL REFERENCES collaborations(id) ON DELETE CASCADE,
            source_session_id TEXT NOT NULL,
            target_session_id TEXT NOT NULL,
            forward_mode TEXT NOT NULL DEFAULT 'full',
            created_at TEXT NOT NULL,
            UNIQUE(collaboration_id, source_session_id, target_session_id)
        );
        CREATE INDEX IF NOT EXISTS idx_collab_edges_source
            ON collaboration_edges(collaboration_id, source_session_id);

        INSERT OR IGNORE INTO collaboration_members(collaboration_id, session_id, role, created_at)
            SELECT id, initiator_session_id, 'initiator', created_at FROM collaborations;
        INSERT OR IGNORE INTO collaboration_members(collaboration_id, session_id, role, created_at)
            SELECT id, partner_session_id, 'partner', created_at FROM collaborations;

        INSERT OR IGNORE INTO collaboration_edges(
            id, collaboration_id, source_session_id, target_session_id, forward_mode, created_at
        )
            SELECT lower(hex(randomblob(16))), id, initiator_session_id, partner_session_id,
                   'full', created_at FROM collaborations;
        INSERT OR IGNORE INTO collaboration_edges(
            id, collaboration_id, source_session_id, target_session_id, forward_mode, created_at
        )
            SELECT lower(hex(randomblob(16))), id, partner_session_id, initiator_session_id,
                   'full', created_at FROM collaborations WHERE direction='two_way';
        """,
    ),
    (
        3,
        """
        CREATE TABLE IF NOT EXISTS execution_events (
            id TEXT PRIMARY KEY,
            session_id TEXT,
            turn_id TEXT,
            task_id TEXT,
            collaboration_id TEXT,
            kind TEXT NOT NULL,
            tool_name TEXT,
            status TEXT,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_exec_session_time
            ON execution_events(session_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_exec_turn
            ON execution_events(turn_id);
        CREATE INDEX IF NOT EXISTS idx_exec_kind_time
            ON execution_events(kind, created_at);
        """,
    ),
    (
        4,
        """
        CREATE TABLE IF NOT EXISTS tasks (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            goal TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'draft',
            owner_session_id TEXT,
            constraints_json TEXT NOT NULL DEFAULT '{}',
            budget_json TEXT NOT NULL DEFAULT '{}',
            progress_json TEXT NOT NULL DEFAULT '{}',
            acceptance_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            started_at TEXT,
            finished_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status, updated_at);
        CREATE INDEX IF NOT EXISTS idx_tasks_owner ON tasks(owner_session_id, updated_at);

        CREATE TABLE IF NOT EXISTS task_sessions (
            task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
            role TEXT NOT NULL DEFAULT 'member',
            created_at TEXT NOT NULL,
            PRIMARY KEY (task_id, session_id)
        );
        CREATE INDEX IF NOT EXISTS idx_task_sessions_session ON task_sessions(session_id);

        ALTER TABLE turns ADD COLUMN task_id TEXT;
        ALTER TABLE deliveries ADD COLUMN task_id TEXT;
        ALTER TABLE tool_calls ADD COLUMN task_id TEXT;
        ALTER TABLE collaborations ADD COLUMN task_id TEXT;

        CREATE TABLE IF NOT EXISTS recovery_actions (
            id TEXT PRIMARY KEY,
            delivery_id TEXT NOT NULL,
            action TEXT NOT NULL,
            actor TEXT NOT NULL DEFAULT 'user',
            note TEXT,
            before_status TEXT NOT NULL,
            after_status TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_recovery_delivery
            ON recovery_actions(delivery_id, created_at);

        CREATE TABLE IF NOT EXISTS external_effects (
            id TEXT PRIMARY KEY,
            idempotency_key TEXT NOT NULL UNIQUE,
            delivery_id TEXT,
            session_id TEXT NOT NULL,
            turn_id TEXT,
            task_id TEXT,
            tool_call_id TEXT,
            tool_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'started',
            args_hash TEXT,
            result_json TEXT,
            error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_external_effects_delivery
            ON external_effects(delivery_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_external_effects_turn
            ON external_effects(turn_id, created_at);

        INSERT OR IGNORE INTO tasks(
            id, title, goal, status, owner_session_id, constraints_json,
            budget_json, progress_json, acceptance_json, created_at, updated_at,
            started_at, finished_at
        )
        SELECT
            'task_legacy_' || c.id,
            substr(COALESCE(c.initial_task, '协作任务'), 1, 120),
            COALESCE(c.initial_task, ''),
            CASE c.status
                WHEN 'running' THEN 'running'
                WHEN 'paused' THEN 'paused'
                WHEN 'ended' THEN 'completed'
                WHEN 'failed' THEN 'failed'
                ELSE 'draft'
            END,
            c.initiator_session_id,
            '{}', '{}',
            json_object('legacy_collaboration_id', c.id),
            json_object('legacy', 1),
            c.created_at, c.updated_at, c.created_at,
            CASE WHEN c.status IN ('ended','failed') THEN c.updated_at ELSE NULL END
        FROM collaborations c;

        INSERT OR IGNORE INTO task_sessions(task_id, session_id, role, created_at)
            SELECT 'task_legacy_' || m.collaboration_id, m.session_id, m.role, m.created_at
            FROM collaboration_members m;

        UPDATE collaborations
            SET task_id = 'task_legacy_' || id
            WHERE task_id IS NULL;

        UPDATE turns
            SET task_id = 'task_legacy_' || collaboration_id
            WHERE collaboration_id IS NOT NULL AND task_id IS NULL;

        UPDATE deliveries
            SET task_id = 'task_legacy_' || collaboration_id
            WHERE collaboration_id IS NOT NULL AND task_id IS NULL;

        UPDATE tool_calls
            SET task_id = (SELECT t.task_id FROM turns t WHERE t.id = tool_calls.turn_id)
            WHERE task_id IS NULL AND turn_id IS NOT NULL;
        """,
    ),
    (5, """
        ALTER TABLE external_effects ADD COLUMN policy TEXT NOT NULL DEFAULT 'unknown';
        ALTER TABLE external_effects ADD COLUMN idempotency_scope TEXT;
        ALTER TABLE external_effects ADD COLUMN attempt_count INTEGER NOT NULL DEFAULT 1;

        CREATE INDEX IF NOT EXISTS idx_external_effects_key
            ON external_effects(idempotency_key);
        CREATE INDEX IF NOT EXISTS idx_external_effects_task
            ON external_effects(task_id, created_at);

        CREATE TABLE IF NOT EXISTS budget_events (
            id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            limit_value TEXT,
            observed_value TEXT,
            action TEXT NOT NULL DEFAULT 'paused',
            note TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_budget_events_task
            ON budget_events(task_id, created_at);
        """,
    ),
    (6, """
        CREATE TABLE IF NOT EXISTS agents (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'worker',
            description TEXT NOT NULL DEFAULT '',
            model_config_id TEXT NOT NULL REFERENCES model_configs(id) ON DELETE RESTRICT,
            adapter_type TEXT NOT NULL DEFAULT 'pydantic_ai',
            system_prompt TEXT NOT NULL DEFAULT '',
            tool_policy_json TEXT NOT NULL DEFAULT '{}',
            permissions_json TEXT NOT NULL DEFAULT '{"read":true,"write":false,"terminal":false,"dangerous":false}',
            default_workspace TEXT,
            memory_scope TEXT NOT NULL DEFAULT 'session',
            enabled INTEGER NOT NULL DEFAULT 1,
            archived INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_agents_archived ON agents(archived, updated_at);

        ALTER TABLE sessions ADD COLUMN agent_id TEXT REFERENCES agents(id) ON DELETE RESTRICT;
        ALTER TABLE sessions ADD COLUMN agent_snapshot_json TEXT NOT NULL DEFAULT '{}';
        ALTER TABLE sessions ADD COLUMN session_overrides_json TEXT NOT NULL DEFAULT '{}';
        ALTER TABLE sessions ADD COLUMN tool_policy_json TEXT NOT NULL DEFAULT '{}';
        ALTER TABLE sessions ADD COLUMN memory_scope TEXT NOT NULL DEFAULT 'session';
        CREATE INDEX IF NOT EXISTS idx_sessions_agent ON sessions(agent_id);

        -- Every legacy Session gets exactly one private Legacy Agent. No name-based
        -- merging: identical prompts do not prove the user intended one Agent.
        INSERT OR IGNORE INTO agents(
            id, name, role, description, model_config_id, adapter_type,
            system_prompt, tool_policy_json, permissions_json, default_workspace,
            memory_scope, enabled, archived, created_at, updated_at
        )
        SELECT
            'agent_legacy_' || id,
            name || '（legacy）',
            'worker',
            '',
            model_config_id,
            adapter_type,
            system_prompt,
            '{}',
            permissions_json,
            workspace_path,
            'session',
            1,
            0,
            created_at,
            updated_at
        FROM sessions;

        UPDATE sessions
        SET agent_id = 'agent_legacy_' || id
        WHERE agent_id IS NULL;

        UPDATE sessions
        SET agent_snapshot_json = json_object(
            'id', 'agent_legacy_' || id,
            'name', name || '（legacy）',
            'role', 'worker',
            'description', '',
            'model_config_id', model_config_id,
            'adapter_type', adapter_type,
            'system_prompt', system_prompt,
            'tool_policy', json('{}'),
            'permissions', json(permissions_json),
            'default_workspace', workspace_path,
            'memory_scope', 'session'
        )
        WHERE agent_snapshot_json = '{}';
        """,
    ),
    (7, """
        CREATE TABLE IF NOT EXISTS session_events (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL,
            session_id TEXT,
            collaboration_id TEXT,
            turn_id TEXT,
            task_id TEXT,
            status TEXT,
            payload_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_session_events_session
            ON session_events(session_id, seq);
        CREATE INDEX IF NOT EXISTS idx_session_events_collab
            ON session_events(collaboration_id, seq);
        CREATE INDEX IF NOT EXISTS idx_session_events_kind
            ON session_events(kind, seq);

        CREATE TABLE IF NOT EXISTS session_subscriptions (
            id TEXT PRIMARY KEY,
            subscriber_session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
            collaboration_id TEXT REFERENCES collaborations(id) ON DELETE CASCADE,
            source_session_ids_json TEXT NOT NULL DEFAULT '[]',
            event_kinds_json TEXT NOT NULL DEFAULT '[]',
            filter_json TEXT NOT NULL DEFAULT '{}',
            trigger_mode TEXT NOT NULL DEFAULT 'observe',
            enabled INTEGER NOT NULL DEFAULT 1,
            cursor_seq INTEGER NOT NULL DEFAULT 0,
            batch_window_ms INTEGER NOT NULL DEFAULT 1000,
            max_events_per_wake INTEGER NOT NULL DEFAULT 20,
            max_wakes_per_minute INTEGER NOT NULL DEFAULT 6,
            cooldown_s INTEGER NOT NULL DEFAULT 10,
            max_chain_depth INTEGER NOT NULL DEFAULT 8,
            max_inbox_pending INTEGER NOT NULL DEFAULT 500,
            priority INTEGER NOT NULL DEFAULT 0,
            expires_at TEXT,
            last_wake_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_subscriptions_subscriber
            ON session_subscriptions(subscriber_session_id, enabled);
        CREATE INDEX IF NOT EXISTS idx_subscriptions_collab
            ON session_subscriptions(collaboration_id, enabled);

        CREATE TABLE IF NOT EXISTS session_inbox (
            id TEXT PRIMARY KEY,
            subscription_id TEXT NOT NULL REFERENCES session_subscriptions(id) ON DELETE CASCADE,
            session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
            event_seq INTEGER NOT NULL,
            event_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            payload_json TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'queued',
            attempt_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            claimed_at TEXT,
            consumed_at TEXT,
            error TEXT,
            UNIQUE(subscription_id, event_seq)
        );
        CREATE INDEX IF NOT EXISTS idx_inbox_session
            ON session_inbox(session_id, status, created_at);
        CREATE INDEX IF NOT EXISTS idx_inbox_subscription
            ON session_inbox(subscription_id, status, event_seq);

        ALTER TABLE turns ADD COLUMN subscription_id TEXT;
        ALTER TABLE turns ADD COLUMN inbox_event_id TEXT;
        CREATE INDEX IF NOT EXISTS idx_turns_subscription
            ON turns(subscription_id);
        """,
    ),
    (8, """
        ALTER TABLE session_events ADD COLUMN source_session_id TEXT;
        ALTER TABLE session_events ADD COLUMN trace_id TEXT;
        ALTER TABLE session_events ADD COLUMN correlation_id TEXT;
        ALTER TABLE session_events ADD COLUMN causation_id TEXT;
        ALTER TABLE session_events ADD COLUMN root_turn_id TEXT;
        ALTER TABLE session_events ADD COLUMN chain_depth INTEGER NOT NULL DEFAULT 0;
        CREATE INDEX IF NOT EXISTS idx_session_events_source
            ON session_events(source_session_id, seq);
        CREATE INDEX IF NOT EXISTS idx_session_events_trace
            ON session_events(trace_id, seq);
        CREATE INDEX IF NOT EXISTS idx_session_events_root
            ON session_events(root_turn_id, seq);

        ALTER TABLE turns ADD COLUMN trace_id TEXT;
        ALTER TABLE turns ADD COLUMN correlation_id TEXT;
        ALTER TABLE turns ADD COLUMN causation_id TEXT;
        ALTER TABLE turns ADD COLUMN root_turn_id TEXT;
        ALTER TABLE turns ADD COLUMN chain_depth INTEGER NOT NULL DEFAULT 0;
        CREATE INDEX IF NOT EXISTS idx_turns_root ON turns(root_turn_id);

        ALTER TABLE deliveries ADD COLUMN chain_depth INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE deliveries ADD COLUMN trace_id TEXT;
        ALTER TABLE deliveries ADD COLUMN correlation_id TEXT;

        ALTER TABLE session_subscriptions ADD COLUMN status TEXT NOT NULL DEFAULT 'watching';
        ALTER TABLE session_subscriptions ADD COLUMN status_reason TEXT;
        ALTER TABLE session_subscriptions ADD COLUMN backfill_mode TEXT NOT NULL DEFAULT 'now';
        ALTER TABLE session_subscriptions ADD COLUMN backfill_from_seq INTEGER;
        ALTER TABLE session_subscriptions ADD COLUMN backfill_from_time TEXT;
        ALTER TABLE session_subscriptions ADD COLUMN backfill_limit INTEGER NOT NULL DEFAULT 200;
        CREATE INDEX IF NOT EXISTS idx_subscriptions_status
            ON session_subscriptions(status, subscriber_session_id);

        CREATE TABLE IF NOT EXISTS subscription_wake_grants (
            id TEXT PRIMARY KEY,
            subscription_id TEXT NOT NULL REFERENCES session_subscriptions(id) ON DELETE CASCADE,
            granted_by TEXT NOT NULL,
            grant_kind TEXT NOT NULL DEFAULT 'user',
            scope_json TEXT NOT NULL DEFAULT '{}',
            reason TEXT,
            granted_at TEXT NOT NULL,
            expires_at TEXT,
            revoked_at TEXT
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_wake_grant_active
            ON subscription_wake_grants(subscription_id) WHERE revoked_at IS NULL;

        CREATE TABLE IF NOT EXISTS permission_grants (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
            permission TEXT NOT NULL,
            granted_by TEXT NOT NULL,
            reason TEXT,
            granted_at TEXT NOT NULL,
            expires_at TEXT,
            revoked_at TEXT,
            UNIQUE(session_id, permission)
        );

        ALTER TABLE sessions ADD COLUMN connection_status TEXT NOT NULL DEFAULT 'unknown';
        ALTER TABLE sessions ADD COLUMN connection_detail TEXT;
        ALTER TABLE sessions ADD COLUMN last_connected_at TEXT;

        CREATE TABLE IF NOT EXISTS turn_verifications (
            id TEXT PRIMARY KEY,
            turn_id TEXT NOT NULL,
            session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
            reason TEXT NOT NULL,
            evidence_json TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'pending',
            resolved_by TEXT,
            resolved_at TEXT,
            note TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(turn_id)
        );
        CREATE INDEX IF NOT EXISTS idx_turn_verifications_status
            ON turn_verifications(status, created_at);

        CREATE TABLE IF NOT EXISTS session_wake_ledger (
            session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
            wake_key TEXT NOT NULL,
            event_id TEXT NOT NULL,
            subscription_id TEXT,
            created_at TEXT NOT NULL,
            PRIMARY KEY (session_id, wake_key)
        );
        CREATE INDEX IF NOT EXISTS idx_wake_ledger_created
            ON session_wake_ledger(created_at);
        """),
    (9, """
        CREATE TABLE IF NOT EXISTS session_deletions (
            session_id TEXT PRIMARY KEY, keep_memory INTEGER NOT NULL,
            requested_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, completed_at TEXT
        );
        CREATE TABLE IF NOT EXISTS archived_session_memories (
            session_id TEXT PRIMARY KEY REFERENCES session_deletions(session_id),
            name TEXT NOT NULL, agent TEXT NOT NULL, workspace TEXT NOT NULL,
            files_json TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_inbox_collab_event ON session_inbox(session_id,status,
            COALESCE(json_extract(CASE WHEN json_valid(payload_json) THEN payload_json ELSE '{}' END,
            '$.collaboration_id'), ''),event_seq);
    """),
    (10, """
        -- Long-term memory M0: spaces are the authoritative grouping; entries are
        -- the fact source. The legacy official `memory_files` table in memory.db
        -- remains an injection projection rendered from entries (see
        -- docs/design/memory/AUDIT-AND-MODEL.md). No strong foreign keys:
        -- referential integrity is enforced in the service layer, matching the
        -- existing repository style.

        CREATE TABLE IF NOT EXISTS memory_spaces (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            owner_id TEXT,
            name TEXT,
            workgroup_id TEXT,
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL,
            archived_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_spaces_kind ON memory_spaces(kind, status);
        CREATE INDEX IF NOT EXISTS idx_spaces_owner ON memory_spaces(owner_id);

        CREATE TABLE IF NOT EXISTS memory_entries (
            id TEXT PRIMARY KEY,
            space_id TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'note',
            title TEXT,
            content TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'auto',
            contributed_session_id TEXT,
            content_hash TEXT,
            lineage_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            deleted_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_entries_space ON memory_entries(space_id, deleted_at);
        CREATE INDEX IF NOT EXISTS idx_entries_lineage ON memory_entries(lineage_id);
        CREATE INDEX IF NOT EXISTS idx_entries_hash ON memory_entries(space_id, content_hash);

        CREATE TABLE IF NOT EXISTS memory_grants (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            space_id TEXT NOT NULL,
            permission TEXT NOT NULL,
            mode TEXT NOT NULL,
            expires_at TEXT,
            revoked_at TEXT,
            consumed_at TEXT,
            granted_by TEXT NOT NULL,
            reason TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(session_id, space_id, permission)
        );
        CREATE INDEX IF NOT EXISTS idx_grants_session ON memory_grants(session_id, revoked_at);
        CREATE INDEX IF NOT EXISTS idx_grants_space ON memory_grants(space_id, revoked_at);

        CREATE TABLE IF NOT EXISTS memory_access_log (
            id TEXT PRIMARY KEY,
            session_id TEXT,
            space_id TEXT,
            action TEXT NOT NULL,
            entry_id TEXT,
            reason TEXT,
            source TEXT,
            at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_log_session ON memory_access_log(session_id, at);
        CREATE INDEX IF NOT EXISTS idx_log_space ON memory_access_log(space_id, at);
        CREATE INDEX IF NOT EXISTS idx_log_action ON memory_access_log(action, at);

        CREATE TABLE IF NOT EXISTS memory_workgroup_members (
            workgroup_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'member',
            joined_at TEXT NOT NULL,
            left_at TEXT,
            PRIMARY KEY(workgroup_id, session_id)
        );
        CREATE INDEX IF NOT EXISTS idx_wg_members_session ON memory_workgroup_members(session_id, left_at);

        CREATE TABLE IF NOT EXISTS memory_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
    """),
    (11, """
        -- H1 Budget 多维聚合 + Execution Guard。只新增表，不修改既有列。
        -- 每次记录一行，聚合在查询侧完成；cost 仅在供应商真实返回时记为 known，
        -- 其余一律 cost_usd=NULL、cost_status='unknown'，不编造价格。

        CREATE TABLE IF NOT EXISTS harness_budget_usage (
            id TEXT PRIMARY KEY,
            scope_kind TEXT NOT NULL,
            scope_id TEXT NOT NULL,
            session_id TEXT,
            task_id TEXT,
            provider TEXT,
            model TEXT,
            input_tokens INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0,
            cache_read_tokens INTEGER NOT NULL DEFAULT 0,
            cache_write_tokens INTEGER NOT NULL DEFAULT 0,
            cost_usd REAL,
            cost_status TEXT NOT NULL DEFAULT 'unknown',
            requests INTEGER NOT NULL DEFAULT 1,
            at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_hbu_scope_time
            ON harness_budget_usage(scope_kind, scope_id, at);
        CREATE INDEX IF NOT EXISTS idx_hbu_provider_time
            ON harness_budget_usage(provider, at);

        CREATE TABLE IF NOT EXISTS harness_guard_events (
            id TEXT PRIMARY KEY,
            session_id TEXT,
            turn_id TEXT,
            kind TEXT NOT NULL,
            tool_name TEXT,
            fingerprint TEXT,
            count INTEGER NOT NULL DEFAULT 1,
            detail_json TEXT NOT NULL DEFAULT '{}',
            at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_hge_session_turn
            ON harness_guard_events(session_id, turn_id);

        CREATE TABLE IF NOT EXISTS harness_checkpoints (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            turn_id TEXT,
            step INTEGER NOT NULL,
            state_json TEXT NOT NULL,
            at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_hcp_session_turn_step
            ON harness_checkpoints(session_id, turn_id, step);

        -- H0 §4 统一引擎配置：(engine, key) 主键；value_json 为 JSON 文本。
        CREATE TABLE IF NOT EXISTS harness_settings (
            engine TEXT NOT NULL,
            key TEXT NOT NULL,
            value_json TEXT NOT NULL DEFAULT 'null',
            updated_at TEXT NOT NULL,
            PRIMARY KEY(engine, key)
        );
    """),
    (12, """
        -- H1 契约 §3：结构化错误对象持久化。payload_json 为 AgentError.to_dict()
        -- 加上 turn_status/partial_text_saved/partial_chars 等收尾上下文；写入前
        -- 已过 redact。retryable 落 0/1 便于查询侧直接过滤。
        CREATE TABLE IF NOT EXISTS turn_errors (
            id TEXT PRIMARY KEY,
            session_id TEXT,
            turn_id TEXT,
            category TEXT NOT NULL,
            code TEXT NOT NULL,
            http_status INTEGER,
            request_id TEXT,
            retryable INTEGER NOT NULL DEFAULT 0,
            payload_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_turn_errors_session_time
            ON turn_errors(session_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_turn_errors_turn
            ON turn_errors(turn_id);
    """),
    (13, """
        -- 多 Agent 群组会话：群组是协作之上的薄控制器，成员仍各持独立 Session。
        -- speak_policy 第一版固定 round_robin（确定性发言顺序，无大模型主持人）。
        CREATE TABLE IF NOT EXISTS agent_groups (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            objective TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active',
            workspace_path TEXT,
            speak_policy TEXT NOT NULL DEFAULT 'round_robin',
            max_rounds INTEGER NOT NULL DEFAULT 0,
            auto_relay INTEGER NOT NULL DEFAULT 1,
            collaboration_id TEXT,
            task_id TEXT,
            ended_reason TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_agent_groups_status
            ON agent_groups(status, created_at DESC);

        CREATE TABLE IF NOT EXISTS group_members (
            group_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'member',
            speak_order INTEGER NOT NULL DEFAULT 0,
            joined_at TEXT NOT NULL,
            PRIMARY KEY (group_id, session_id)
        );
        CREATE INDEX IF NOT EXISTS idx_group_members_order
            ON group_members(group_id, speak_order ASC);
    """),
    (
        14,
        """
        -- R3-MSG 一期：群组消息独立持久化（契约 docs/messaging/MESSAGE-CONTRACT.md）。
        -- 只新增表，不修改 messages / deliveries，旧路径可随时回退。
        CREATE TABLE IF NOT EXISTS conversations (
            id TEXT PRIMARY KEY,
            type TEXT NOT NULL,
            ref_id TEXT NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(type, ref_id)
        );
        CREATE INDEX IF NOT EXISTS idx_conversations_ref ON conversations(type, ref_id);

        CREATE TABLE IF NOT EXISTS conversation_messages (
            id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            sequence INTEGER NOT NULL,
            sender_id TEXT NOT NULL,
            sender_type TEXT NOT NULL,
            content TEXT NOT NULL,
            source_session_id TEXT,
            source_turn_id TEXT,
            delivery_id TEXT,
            target_session_id TEXT,
            causation_id TEXT,
            client_message_id TEXT,
            status TEXT NOT NULL DEFAULT 'created',
            metadata_json TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(conversation_id, sequence)
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_cmsg_client
            ON conversation_messages(conversation_id, client_message_id)
            WHERE client_message_id IS NOT NULL;
        CREATE INDEX IF NOT EXISTS idx_cmsg_conv_seq
            ON conversation_messages(conversation_id, sequence);

        -- 投递关联到消息：Message 与 Delivery 仍是两张表，此处只加外键列。
        ALTER TABLE deliveries ADD COLUMN message_id TEXT;
        CREATE INDEX IF NOT EXISTS idx_deliveries_message ON deliveries(message_id);
    """),
    (
        15,
        """
        -- G1/G2/G3：群组自动运行（轮次 / 验收 / 插话）。
        -- 只加列和一张新表，不改既有列语义，旧群组默认 round_no=0、verdict=NULL（=待验收）。
        ALTER TABLE agent_groups ADD COLUMN round_no INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE agent_groups ADD COLUMN verdict TEXT;
        ALTER TABLE agent_groups ADD COLUMN verdict_reason TEXT;
        ALTER TABLE agent_groups ADD COLUMN retry_limit INTEGER NOT NULL DEFAULT 1;
        ALTER TABLE agent_groups ADD COLUMN retry_count INTEGER NOT NULL DEFAULT 0;

        -- 人工插话队列：不打断正在执行的轮次，在下一个安全边界统一处理。
        CREATE TABLE IF NOT EXISTS group_interjections (
            id TEXT PRIMARY KEY,
            group_id TEXT NOT NULL,
            message_id TEXT,
            sender_id TEXT NOT NULL,
            content TEXT NOT NULL,
            mention_session_ids TEXT NOT NULL DEFAULT '[]',
            mode TEXT NOT NULL DEFAULT 'safe',
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            handled_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_group_interjections_pending
            ON group_interjections(group_id, status, created_at);
    """),
    (16, """
        -- Execution Control Plane（H1.1）：检查点扩展 + 控制状态。
        -- 检查点必须能按 Task 归属与审计恢复；控制状态与既有 Task.status 分离，
        -- 存 tasks.progress.control_status，避免破坏既有枚举与前端契约。
        ALTER TABLE harness_checkpoints ADD COLUMN task_id TEXT;
        ALTER TABLE harness_checkpoints ADD COLUMN policy_version INTEGER NOT NULL DEFAULT 1;
        ALTER TABLE harness_checkpoints ADD COLUMN reason TEXT NOT NULL DEFAULT '';
        ALTER TABLE harness_checkpoints ADD COLUMN checksum TEXT NOT NULL DEFAULT '';
        CREATE INDEX IF NOT EXISTS idx_hcp_task_step
            ON harness_checkpoints(task_id, step DESC);
    """),
    (17, """
        -- Execution Control Plane H1.2：预算账户账本 + 消耗账本 + 申请审批。
        -- 账户按 Task 归属（parent 可选 Group）；预留/结算事务化，
        -- idempotency_key 保证重复结算幂等；measurement_status 区分真实/估算。
        CREATE TABLE IF NOT EXISTS harness_budget_accounts (
            id TEXT PRIMARY KEY,
            scope_type TEXT NOT NULL,
            scope_id TEXT NOT NULL,
            parent_account_id TEXT,
            policy_version INTEGER NOT NULL DEFAULT 1,
            initial_grant TEXT NOT NULL DEFAULT '{}',
            extension_grant TEXT NOT NULL DEFAULT '{}',
            consumed TEXT NOT NULL DEFAULT '{}',
            reserved TEXT NOT NULL DEFAULT '{}',
            hard_cap TEXT NOT NULL DEFAULT '{}',
            version INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_hba_scope
            ON harness_budget_accounts(scope_type, scope_id);

        CREATE TABLE IF NOT EXISTS harness_budget_events (
            id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL,
            agent_id TEXT,
            turn_id TEXT,
            tool_call_id TEXT,
            dimension TEXT NOT NULL,
            amount REAL NOT NULL DEFAULT 0,
            source TEXT NOT NULL DEFAULT 'unknown',
            measurement_status TEXT NOT NULL DEFAULT 'estimated',
            idempotency_key TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_hbe_task_dim
            ON harness_budget_events(task_id, dimension, created_at);

        CREATE TABLE IF NOT EXISTS harness_budget_grants (
            id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL,
            supervisor_run_id TEXT,
            requested_budget TEXT NOT NULL DEFAULT '{}',
            approved_budget TEXT NOT NULL DEFAULT '{}',
            decision TEXT NOT NULL DEFAULT 'pending',
            reason TEXT NOT NULL DEFAULT '',
            evidence_refs TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL,
            decided_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_hbg_task
            ON harness_budget_grants(task_id, created_at);
    """),
    (18, """
        -- V3 核心架构：Agent/Session/Group 解耦。
        -- 1) sessions 增加 context_kind：direct（日常对话）| task（任务会话）|
        --    group_member（群组成员执行上下文）。旧行全部视为 task（历史保真）。
        ALTER TABLE sessions ADD COLUMN context_kind TEXT NOT NULL DEFAULT 'task';
        ALTER TABLE sessions ADD COLUMN parent_group_session_id TEXT;
        CREATE INDEX IF NOT EXISTS idx_sessions_context ON sessions(context_kind);
        -- 2) 群组成员锚定员工身份（V3 G02）；旧行 session_id 仍保留为执行载体。
        ALTER TABLE group_members ADD COLUMN agent_id TEXT;
        CREATE INDEX IF NOT EXISTS idx_gm_agent ON group_members(agent_id);
        -- 3) 群组会话实体：一次具体协作的独立工作区与状态。
        CREATE TABLE IF NOT EXISTS group_sessions (
            id TEXT PRIMARY KEY,
            group_id TEXT NOT NULL REFERENCES agent_groups(id) ON DELETE CASCADE,
            title TEXT NOT NULL DEFAULT '',
            objective TEXT NOT NULL DEFAULT '',
            workspace_path TEXT,
            status TEXT NOT NULL DEFAULT 'active',
            round_no INTEGER NOT NULL DEFAULT 0,
            max_rounds INTEGER NOT NULL DEFAULT 0,
            budget_policy_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_gs_group ON group_sessions(group_id, created_at DESC);
        -- 4) Agent 实体补全：avatar / skill_ids / default_budget_policy。
        ALTER TABLE agents ADD COLUMN avatar TEXT NOT NULL DEFAULT '';
        ALTER TABLE agents ADD COLUMN skill_ids_json TEXT NOT NULL DEFAULT '[]';
        ALTER TABLE agents ADD COLUMN default_budget_policy_json TEXT NOT NULL DEFAULT '{}';
    """),
    (19, """
        -- V3.3：SDK 原生会话绑定（G07）——native id 按 context 隔离，不跨 context 复用。
        CREATE TABLE IF NOT EXISTS sdk_bindings (
            id TEXT PRIMARY KEY,
            context_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            adapter_id TEXT NOT NULL,
            native_session_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (context_id, adapter_id),
            UNIQUE (adapter_id, native_session_id)
        );
        CREATE INDEX IF NOT EXISTS idx_sdk_context ON sdk_bindings(context_id);
    """),
    (20, """
        -- V3.3：Context Manifest——每次模型请求落库，运行时断言隔离（G06）。
        CREATE TABLE IF NOT EXISTS context_manifests (
            id TEXT PRIMARY KEY,
            turn_id TEXT NOT NULL,
            step INTEGER NOT NULL,
            source_message_ids_json TEXT NOT NULL DEFAULT '[]',
            source_conversation_ids_json TEXT NOT NULL DEFAULT '[]',
            native_session_id TEXT NOT NULL,
            adapter_id TEXT NOT NULL DEFAULT 'pydantic_ai',
            context_session_id TEXT NOT NULL,
            recorded_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_cmf_turn ON context_manifests(turn_id, step);
    """),
    (21, """
        -- V3.4：群组会话成员快照（会话开始时从 group_members 冻结）+ 编排器运行状态。
        CREATE TABLE IF NOT EXISTS group_session_members (
            group_session_id TEXT NOT NULL REFERENCES group_sessions(id) ON DELETE CASCADE,
            agent_id TEXT NOT NULL,
            role TEXT NOT NULL,
            sequence INTEGER NOT NULL,
            permission TEXT NOT NULL DEFAULT '{}',
            context_id TEXT NOT NULL,
            PRIMARY KEY (group_session_id, agent_id)
        );
        CREATE TABLE IF NOT EXISTS group_run_state (
            group_session_id TEXT PRIMARY KEY REFERENCES group_sessions(id) ON DELETE CASCADE,
            state TEXT NOT NULL DEFAULT 'created',
            current_round INTEGER NOT NULL DEFAULT 0,
            next_member TEXT,
            pending_turn_id TEXT,
            version INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL
        );
    """),
    (22, """
        -- 传递流程 knob：task（消息当任务轮跑工具）/ message（会话式收消息自然回复）。
        ALTER TABLE agent_groups ADD COLUMN handoff TEXT NOT NULL DEFAULT 'task';
    """),
    (23, """
        -- 群组人工传递编排：每个来源成员最多指定一个接收方；双向线路反向复用同一头尾文本。
        CREATE TABLE IF NOT EXISTS group_routes (
            id TEXT PRIMARY KEY,
            group_id TEXT NOT NULL REFERENCES agent_groups(id) ON DELETE CASCADE,
            source_session_id TEXT NOT NULL,
            target_session_id TEXT NOT NULL,
            direction TEXT NOT NULL DEFAULT 'one_way',
            header_text TEXT NOT NULL DEFAULT '',
            footer_text TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(group_id, source_session_id)
        );
        CREATE INDEX IF NOT EXISTS idx_group_routes_target
            ON group_routes(group_id, target_session_id);
    """),
    (24, """
        -- P0：清理 R3-MSG 早期把 GroupSession id 当群组 id 建出的孤儿会话。
        -- 正确 ref 是 AgentGroup id（grp_*）；gse_* 会话没有任何读取路径。
        DELETE FROM conversation_messages
        WHERE conversation_id IN (
            SELECT id FROM conversations
            WHERE type='group' AND substr(ref_id, 1, 4) = 'gse_'
        );
        DELETE FROM conversations
        WHERE type='group' AND substr(ref_id, 1, 4) = 'gse_';
    """),
    (25, """
        -- A08：事务事件箱（outbox）。业务状态与关键事件在同一事务落库，
        -- 提交后由运行时可靠分发；消费者用 event_id 去重。
        CREATE TABLE IF NOT EXISTS event_outbox (
            id TEXT PRIMARY KEY,
            event_id TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL,
            session_id TEXT,
            task_id TEXT,
            turn_id TEXT,
            collaboration_id TEXT,
            group_id TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            payload_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            published_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_event_outbox_pending
            ON event_outbox(status, created_at ASC);
        CREATE INDEX IF NOT EXISTS idx_event_outbox_event
            ON event_outbox(event_id);
    """),
    (26, """
        -- 群组工具执行能力：人工为每个成员定义在群组范围内可用的操作。
        -- 权限可与会话权限"放大"（临时授权，仅在群组内生效，不写回会话表）；
        -- allow/deny 复用会话 tool_policy 的工具白名单语义；expires_at 到期自动失效。
        CREATE TABLE IF NOT EXISTS group_member_policy (
            group_id TEXT NOT NULL REFERENCES agent_groups(id) ON DELETE CASCADE,
            session_id TEXT NOT NULL,
            permissions_json TEXT NOT NULL DEFAULT '{}',
            allow_json TEXT NOT NULL DEFAULT '[]',
            deny_json TEXT NOT NULL DEFAULT '[]',
            expires_at TEXT,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (group_id, session_id)
        );
        -- 人工定义的成员分工（群组目标之外，每个成员各自的职责/交付物）。
        ALTER TABLE agent_groups ADD COLUMN member_intents_json TEXT NOT NULL DEFAULT '{}';
    """),
    (27, """
        -- 画布（会话右侧代码图谱/业务思维导图，规格 §7）。
        CREATE TABLE IF NOT EXISTS codegraph_workspaces (
            workspace_id TEXT PRIMARY KEY,
            canonical_root TEXT NOT NULL UNIQUE,
            active_generation_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS codegraph_generations (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL REFERENCES codegraph_workspaces(workspace_id),
            manifest_hash TEXT NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('building','ready','stale','superseded','failed','cancelled','interrupted')),
            provider_version TEXT NOT NULL,
            backend TEXT NOT NULL,
            relative_store_path TEXT NOT NULL,
            git_head TEXT,
            stats_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            completed_at TEXT
        );
        CREATE INDEX IF NOT EXISTS ix_cg_generation_workspace
            ON codegraph_generations(workspace_id, state);
        CREATE TABLE IF NOT EXISTS codegraph_jobs (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL REFERENCES codegraph_workspaces(workspace_id),
            generation_id TEXT NOT NULL REFERENCES codegraph_generations(id),
            owner_conversation_id TEXT NOT NULL,
            provider_job_id TEXT,
            state TEXT NOT NULL CHECK(state IN ('queued','snapshotting','indexing','validating','ready','failed','cancelled','interrupted')),
            progress_json TEXT NOT NULL DEFAULT '{}',
            error_json TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS ux_cg_one_active_job ON codegraph_jobs(workspace_id)
            WHERE state IN ('queued','snapshotting','indexing','validating');
        CREATE TABLE IF NOT EXISTS canvas_documents (
            id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL,
            workspace_id TEXT NOT NULL REFERENCES codegraph_workspaces(workspace_id),
            generation_id TEXT REFERENCES codegraph_generations(id),
            kind TEXT NOT NULL CHECK(kind IN ('structure','dependency','mindmap')),
            title TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('loading','ready','stale','failed')),
            revision INTEGER NOT NULL CHECK(revision >= 1),
            schema_version INTEGER NOT NULL DEFAULT 1,
            graph_json TEXT,
            projection_json TEXT,
            pending_job_id TEXT REFERENCES codegraph_jobs(id),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_canvas_owner
            ON canvas_documents(conversation_id, workspace_id, updated_at);
        CREATE TABLE IF NOT EXISTS canvas_views (
            canvas_id TEXT PRIMARY KEY REFERENCES canvas_documents(id) ON DELETE CASCADE,
            view_revision INTEGER NOT NULL DEFAULT 1,
            state_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS canvas_operations (
            conversation_id TEXT NOT NULL,
            request_id TEXT NOT NULL,
            request_hash TEXT NOT NULL,
            response_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY(conversation_id, request_id)
        );
        CREATE TABLE IF NOT EXISTS canvas_revisions (
            canvas_id TEXT NOT NULL REFERENCES canvas_documents(id) ON DELETE CASCADE,
            revision INTEGER NOT NULL,
            graph_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY(canvas_id, revision)
        );
    """),
    (28, """
        -- 结构化意图（Structured Intent）：
        -- 1) group_intent_signals：成员级显式意图状态 blocked / need_info / handoff；
        --    blocked / need_info 会暂停接力等待人工处理，resume 时统一 resolve。
        -- 2) context_manifests.intent_audit_json：每轮群组注入审计（总目标/成员意图/
        --    本轮 ask/完成判据 是否齐全），用于审计「agent 这一轮到底看到了什么意图」。
        CREATE TABLE IF NOT EXISTS group_intent_signals (
            id TEXT PRIMARY KEY,
            group_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            turn_id TEXT,
            kind TEXT NOT NULL CHECK(kind IN ('blocked','need_info','handoff')),
            reason TEXT NOT NULL DEFAULT '',
            details_json TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','resolved')),
            created_at TEXT NOT NULL,
            resolved_at TEXT,
            resolved_by TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_gis_group
            ON group_intent_signals(group_id, status, created_at);
        CREATE INDEX IF NOT EXISTS idx_gis_turn
            ON group_intent_signals(turn_id);
        ALTER TABLE context_manifests ADD COLUMN intent_audit_json TEXT NOT NULL DEFAULT '{}';
    """),
    (29, """
        -- 结构化意图信号覆盖非群组 relay 协作：
        -- group_intent_signals 沿用 group_id 列作为目标 id（群组 id 或协作 id），
        -- 新增 scope 区分来源（'group' 群组 / 'collab' 独立协作），避免两类查询互相污染。
        ALTER TABLE group_intent_signals ADD COLUMN scope TEXT NOT NULL DEFAULT 'group';
        DROP INDEX IF EXISTS idx_gis_group;
        CREATE INDEX IF NOT EXISTS idx_gis_target
            ON group_intent_signals(scope, group_id, status, created_at);
    """),
    (30, """
        -- D-1 成员完成判据自报（done_criteria 证据，供末位 verdict 聚合验收）；
        -- D-3 群组共享工作区写入声明（同一轮内跨成员写同一相对路径时提示冲突）。
        CREATE TABLE IF NOT EXISTS group_done_criteria_reports (
            id TEXT PRIMARY KEY,
            group_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            turn_id TEXT,
            satisfied INTEGER NOT NULL CHECK(satisfied IN (0,1)),
            evidence TEXT NOT NULL DEFAULT '',
            round_no INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_gdcr_group
            ON group_done_criteria_reports(group_id, round_no, session_id, created_at);

        CREATE TABLE IF NOT EXISTS group_file_writes (
            id TEXT PRIMARY KEY,
            group_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            turn_id TEXT,
            tool TEXT NOT NULL,
            path TEXT NOT NULL,
            round_no INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_gfw_group_path
            ON group_file_writes(group_id, round_no, path, created_at);
    """),
    (31, """
        -- 任务规划双层模型（人定基线不可变 + agent 迭代可见可追溯）
        -- 与事件级同步（append-only stage_events 为真相，stage_projection 为投影）。
        CREATE TABLE IF NOT EXISTS plan_events (
            id TEXT PRIMARY KEY,
            event_id TEXT NOT NULL UNIQUE,
            task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            seq INTEGER NOT NULL,
            kind TEXT NOT NULL,
            source TEXT NOT NULL CHECK(source IN ('human','agent','system')),
            actor TEXT NOT NULL DEFAULT '',
            correlation_id TEXT,
            caused_by TEXT,
            payload_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            UNIQUE(task_id, seq)
        );
        CREATE INDEX IF NOT EXISTS idx_plan_events_task
            ON plan_events(task_id, seq);

        CREATE TABLE IF NOT EXISTS plan_baselines (
            id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            version INTEGER NOT NULL,
            items_json TEXT NOT NULL,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            locked INTEGER NOT NULL DEFAULT 0 CHECK(locked IN (0,1)),
            is_current INTEGER NOT NULL DEFAULT 1 CHECK(is_current IN (0,1)),
            UNIQUE(task_id, version)
        );
        CREATE INDEX IF NOT EXISTS idx_plan_baselines_task
            ON plan_baselines(task_id, version DESC);

        -- 基线原文一旦写入不可改；只允许切换 is_current / locked。
        CREATE TRIGGER IF NOT EXISTS trg_plan_baselines_immutable
        BEFORE UPDATE OF task_id, version, items_json, created_by, created_at ON plan_baselines
        BEGIN
            SELECT RAISE(ABORT, 'plan baseline is immutable');
        END;

        CREATE TABLE IF NOT EXISTS plan_items (
            id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            baseline_id TEXT,
            baseline_item_id TEXT,
            title TEXT NOT NULL,
            criteria TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            source TEXT NOT NULL CHECK(source IN ('human','agent')),
            parent_item_id TEXT,
            parent_revision INTEGER NOT NULL DEFAULT 0,
            revision INTEGER NOT NULL DEFAULT 1,
            approval_status TEXT NOT NULL DEFAULT 'approved'
                CHECK(approval_status IN ('approved','pending_approval','rejected')),
            reason TEXT NOT NULL DEFAULT '',
            patch_json TEXT NOT NULL DEFAULT '{}',
            superseded_by TEXT,
            locked INTEGER NOT NULL DEFAULT 0 CHECK(locked IN (0,1)),
            seq INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_plan_items_task
            ON plan_items(task_id, seq, updated_at);

        CREATE TABLE IF NOT EXISTS stream_versions (
            stream_id TEXT PRIMARY KEY,
            version INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS stage_events (
            id TEXT PRIMARY KEY,
            event_id TEXT NOT NULL UNIQUE,
            stream_id TEXT NOT NULL,
            seq INTEGER NOT NULL,
            kind TEXT NOT NULL,
            actor_session_id TEXT,
            actor_source TEXT NOT NULL DEFAULT 'system'
                CHECK(actor_source IN ('human','agent','system')),
            correlation_id TEXT,
            caused_by TEXT,
            revision INTEGER,
            payload_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            UNIQUE(stream_id, seq)
        );
        CREATE INDEX IF NOT EXISTS idx_stage_events_stream
            ON stage_events(stream_id, seq);
        CREATE INDEX IF NOT EXISTS idx_stage_events_correlation
            ON stage_events(stream_id, correlation_id, seq);

        CREATE TABLE IF NOT EXISTS stage_projection (
            stage_id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            plan_item_id TEXT,
            seq INTEGER NOT NULL DEFAULT 0,
            title TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            attempt INTEGER NOT NULL DEFAULT 0,
            reject_count INTEGER NOT NULL DEFAULT 0,
            max_rework INTEGER NOT NULL DEFAULT 2,
            max_reject INTEGER NOT NULL DEFAULT 1,
            current_revision INTEGER NOT NULL DEFAULT 0,
            producer_session_id TEXT,
            reviewer_session_id TEXT,
            exit_criteria_json TEXT NOT NULL DEFAULT '[]',
            depends_on_json TEXT NOT NULL DEFAULT '[]',
            rollback_to_stage_id TEXT,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_stage_projection_task
            ON stage_projection(task_id, seq);

        CREATE TABLE IF NOT EXISTS stage_artifacts (
            stage_id TEXT NOT NULL,
            revision INTEGER NOT NULL,
            ref TEXT NOT NULL DEFAULT '',
            summary TEXT NOT NULL DEFAULT '',
            actor_session_id TEXT,
            created_at TEXT NOT NULL,
            PRIMARY KEY(stage_id, revision)
        );

        CREATE TABLE IF NOT EXISTS stage_reviews (
            id TEXT PRIMARY KEY,
            stage_id TEXT NOT NULL,
            revision INTEGER NOT NULL,
            decision TEXT NOT NULL CHECK(decision IN ('pass','rework','reject')),
            feedback_json TEXT NOT NULL DEFAULT '{}',
            actor TEXT NOT NULL DEFAULT '',
            event_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(stage_id, revision)
        );
    """),
    (32, """
        -- verifier 角色与可信验证门禁：复用 stage_projection/stage_reviews；
        -- 只新增报告与基线锁定两类审计数据，不改既有任务/群组表语义。
        ALTER TABLE stage_projection ADD COLUMN baseline_paths_json TEXT NOT NULL DEFAULT '[]';
        ALTER TABLE stage_projection ADD COLUMN baseline_commit TEXT;
        ALTER TABLE group_member_policy ADD COLUMN stage_roles_json TEXT NOT NULL DEFAULT '{}';

        CREATE TABLE IF NOT EXISTS stage_baselines (
            stage_id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            paths_json TEXT NOT NULL DEFAULT '[]',
            hashes_json TEXT NOT NULL DEFAULT '{}',
            commit_sha TEXT,
            locked_by TEXT,
            locked_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS verification_reports (
            id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            stage_id TEXT NOT NULL,
            revision INTEGER NOT NULL,
            decision TEXT NOT NULL CHECK(decision IN ('pass','rework','reject')),
            requested_decision TEXT NOT NULL DEFAULT '',
            objective_passed INTEGER NOT NULL DEFAULT 0,
            summary TEXT NOT NULL DEFAULT '',
            checks_json TEXT NOT NULL DEFAULT '[]',
            suggestions_json TEXT NOT NULL DEFAULT '[]',
            replay_json TEXT NOT NULL DEFAULT '{}',
            report_json TEXT NOT NULL DEFAULT '{}',
            actor_session_id TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(stage_id, revision)
        );
        CREATE INDEX IF NOT EXISTS idx_verification_reports_stage
            ON verification_reports(stage_id, revision);
    """),
    (
        33,
        """
        -- 单写者 + 系统控 push：workspace 与 git repo 的明确映射 + 提交绑定。
        -- 默认 repo_root=NULL、repo_required=0，保持既有会话/任务行为不变。
        ALTER TABLE tasks ADD COLUMN repo_root TEXT;
        ALTER TABLE tasks ADD COLUMN repo_required INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE tasks ADD COLUMN push_remote TEXT NOT NULL DEFAULT 'origin';
        ALTER TABLE tasks ADD COLUMN push_branch TEXT;
        ALTER TABLE agent_groups ADD COLUMN repo_root TEXT;
        ALTER TABLE agent_groups ADD COLUMN repo_required INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE stage_artifacts ADD COLUMN commit_sha TEXT;
        CREATE INDEX IF NOT EXISTS idx_stage_events_kind ON stage_events(stream_id, kind, seq);
    """),
    (
        34,
        """
        -- push 自动触发开关：默认关闭，需显式开启 auto_push_on_pass 才在门禁通过后自动 push。
        ALTER TABLE tasks ADD COLUMN auto_push_on_pass INTEGER NOT NULL DEFAULT 0;
    """),
    (
        35,
        """
        -- Agent 自主规划：允许 agent 创建 v1 基线（默认待人工批准），任务级可选自动批准；
        -- 基线记录来源与审批状态，原有人类基线保持 source=human / approved。
        ALTER TABLE tasks ADD COLUMN auto_approve_agent_plan INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE plan_baselines ADD COLUMN source TEXT NOT NULL DEFAULT 'human'
            CHECK(source IN ('human','agent'));
        ALTER TABLE plan_baselines ADD COLUMN approval_status TEXT NOT NULL DEFAULT 'approved'
            CHECK(approval_status IN ('approved','pending_approval','rejected'));
        ALTER TABLE plan_baselines ADD COLUMN approved_by TEXT NOT NULL DEFAULT '';
        CREATE TRIGGER IF NOT EXISTS trg_plan_baselines_source_immutable
        BEFORE UPDATE OF source ON plan_baselines
        BEGIN
            SELECT RAISE(ABORT, 'plan baseline source is immutable');
        END;
    """),
    (
        36,
        """
        -- 基线审批策略：默认 human_only（保守）；agent_reviewer 需指定只读审批会话；
        -- auto 为无人值守自动批准。保留 auto_approve_agent_plan 兼容并回填旧开关。
        ALTER TABLE tasks ADD COLUMN approval_policy TEXT NOT NULL DEFAULT 'human_only'
            CHECK(approval_policy IN ('human_only','agent_reviewer','auto'));
        ALTER TABLE tasks ADD COLUMN approver_session_id TEXT NOT NULL DEFAULT '';
        ALTER TABLE tasks ADD COLUMN requires_human_approval TEXT NOT NULL DEFAULT '[]';
        UPDATE tasks SET approval_policy='auto' WHERE auto_approve_agent_plan=1;
    """),
    (
        37,
        """
        -- Phase 1a 权限申请/审批：
        -- 1) 重建 permission_grants 去掉 UNIQUE(session_id, permission)，为 Phase 1b 多条
        --    scope grant 预留；旧行映射为全 workspace 授权（scope_json=NULL,
        --    legacy_broad_grant=1, risk_tier='high'），granted_by 保留“谁授予的”（legacy 语义），
        --    approver_session_id 区分“哪个审批 session”（旧行为 NULL）。
        -- 2) permission_requests 记录结构化申请与审批状态；scope_json 仅存申请原始
        --    scope 供 Phase 1b 审计，Phase 1a 不生效。expires_at 为申请过期（24h）。
        CREATE TABLE permission_grants_v37 (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
            permission TEXT NOT NULL,
            granted_by TEXT NOT NULL,
            reason TEXT,
            granted_at TEXT NOT NULL,
            expires_at TEXT,
            revoked_at TEXT,
            scope_json TEXT,
            risk_tier TEXT NOT NULL DEFAULT 'high',
            legacy_broad_grant INTEGER NOT NULL DEFAULT 0,
            source_request_id TEXT,
            approver_session_id TEXT,
            grant_event_id TEXT
        );
        INSERT INTO permission_grants_v37(
            id, session_id, permission, granted_by, reason, granted_at, expires_at,
            revoked_at, scope_json, risk_tier, legacy_broad_grant,
            source_request_id, approver_session_id, grant_event_id
        )
        SELECT id, session_id, permission, granted_by, reason, granted_at, expires_at,
               revoked_at, NULL, 'high', 1, NULL, NULL, NULL
        FROM permission_grants;
        DROP TABLE permission_grants;
        ALTER TABLE permission_grants_v37 RENAME TO permission_grants;
        CREATE INDEX idx_permission_grants_session
            ON permission_grants(session_id, permission);
        CREATE TABLE permission_requests (
            id TEXT PRIMARY KEY,
            requester_session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
            permission TEXT NOT NULL,
            scope_json TEXT,
            risk_tier TEXT NOT NULL DEFAULT 'high',
            reason TEXT NOT NULL,
            evidence_json TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK(status IN ('pending','granted','denied','escalated','expired')),
            requested_at TEXT NOT NULL,
            expires_at TEXT,
            decided_at TEXT,
            decided_by TEXT,
            decided_by_session_id TEXT,
            decision_reason TEXT,
            grant_id TEXT
        );
        CREATE INDEX idx_permission_requests_status
            ON permission_requests(status, expires_at);
    """),
    (
        38,
        """
        -- Phase 1b 权限 scope 生效审计：
        -- tool_calls 记录本次调用覆盖它的 grant_id，以及回合中途撤销标记。
        ALTER TABLE tool_calls ADD COLUMN grant_id TEXT;
        ALTER TABLE tool_calls ADD COLUMN grant_revoked_mid_turn INTEGER NOT NULL DEFAULT 0;
        CREATE INDEX idx_tool_calls_grant ON tool_calls(grant_id);
    """),
    (
        39,
        """
        -- 三角色/两道独立关口：producer -> reviewer(A: 测试与结论) -> verifier(B: 完成度事件审计)。
        -- 旧阶段 verifier_session_id 为 NULL 时继续按 reviewer 兼任 verifier 的 legacy 模式。
        ALTER TABLE stage_projection ADD COLUMN verifier_session_id TEXT;

        -- stage_reviews / verification_reports 原 UNIQUE(stage_id, revision) 无法容纳
        -- 同一 revision 两位审核人的独立签字；重建表并加入 gate_role 维度。
        -- 旧记录统一回填 'verifier'，保持 legacy 单签行为不变。
        CREATE TABLE stage_reviews_v39 (
            id TEXT PRIMARY KEY,
            stage_id TEXT NOT NULL,
            revision INTEGER NOT NULL,
            gate_role TEXT NOT NULL DEFAULT 'verifier'
                CHECK(gate_role IN ('reviewer','verifier')),
            decision TEXT NOT NULL CHECK(decision IN ('pass','rework','reject')),
            feedback_json TEXT NOT NULL DEFAULT '{}',
            actor TEXT NOT NULL DEFAULT '',
            event_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(stage_id, revision, gate_role)
        );
        INSERT INTO stage_reviews_v39(
            id, stage_id, revision, gate_role, decision, feedback_json, actor, event_id, created_at
        )
        SELECT id, stage_id, revision, 'verifier', decision, feedback_json, actor, event_id, created_at
        FROM stage_reviews;
        DROP TABLE stage_reviews;
        ALTER TABLE stage_reviews_v39 RENAME TO stage_reviews;

        CREATE TABLE verification_reports_v39 (
            id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            stage_id TEXT NOT NULL,
            revision INTEGER NOT NULL,
            gate_role TEXT NOT NULL DEFAULT 'verifier'
                CHECK(gate_role IN ('reviewer','verifier')),
            decision TEXT NOT NULL CHECK(decision IN ('pass','rework','reject')),
            requested_decision TEXT NOT NULL DEFAULT '',
            objective_passed INTEGER NOT NULL DEFAULT 0,
            summary TEXT NOT NULL DEFAULT '',
            checks_json TEXT NOT NULL DEFAULT '[]',
            suggestions_json TEXT NOT NULL DEFAULT '[]',
            replay_json TEXT NOT NULL DEFAULT '{}',
            report_json TEXT NOT NULL DEFAULT '{}',
            actor_session_id TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(stage_id, revision, gate_role)
        );
        INSERT INTO verification_reports_v39(
            id, task_id, stage_id, revision, gate_role, decision, requested_decision,
            objective_passed, summary, checks_json, suggestions_json, replay_json,
            report_json, actor_session_id, created_at
        )
        SELECT id, task_id, stage_id, revision, 'verifier', decision, requested_decision,
               objective_passed, summary, checks_json, suggestions_json, replay_json,
               report_json, actor_session_id, created_at
        FROM verification_reports;
        DROP TABLE verification_reports;
        ALTER TABLE verification_reports_v39 RENAME TO verification_reports;
        CREATE INDEX idx_verification_reports_stage
            ON verification_reports(stage_id, revision, gate_role);
    """),
    (
        40,
        """
        -- Reuse the existing transactional event_outbox instead of creating a
        -- second queue.  Rebuild the table atomically (rather than seven ALTER
        -- statements) so an interrupted migration does not leave a partially
        -- upgraded table that cannot be replayed from schema version 39.
        BEGIN;
        CREATE TABLE event_outbox_v40 (
            id TEXT PRIMARY KEY,
            event_id TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL,
            session_id TEXT,
            task_id TEXT,
            turn_id TEXT,
            collaboration_id TEXT,
            group_id TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            payload_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            published_at TEXT,
            idempotency_key TEXT,
            effect_type TEXT NOT NULL DEFAULT 'event',
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT NOT NULL DEFAULT '',
            available_at TEXT,
            lease_owner TEXT NOT NULL DEFAULT '',
            lease_expires_at TEXT
        );
        INSERT INTO event_outbox_v40(
            id, event_id, kind, session_id, task_id, turn_id, collaboration_id,
            group_id, status, payload_json, created_at, published_at,
            idempotency_key, effect_type, attempts, last_error, available_at,
            lease_owner, lease_expires_at
        )
        SELECT
            id, event_id, kind, session_id, task_id, turn_id, collaboration_id,
            group_id, status, payload_json, created_at, published_at,
            NULL, 'event', 0, '', created_at, '', NULL
          FROM event_outbox;
        DROP TABLE event_outbox;
        ALTER TABLE event_outbox_v40 RENAME TO event_outbox;
        CREATE INDEX idx_event_outbox_pending
            ON event_outbox(status, created_at ASC);
        CREATE INDEX idx_event_outbox_event
            ON event_outbox(event_id);
        CREATE UNIQUE INDEX idx_event_outbox_idempotency
            ON event_outbox(idempotency_key) WHERE idempotency_key IS NOT NULL;
        CREATE INDEX idx_event_outbox_due
            ON event_outbox(status, available_at, created_at);
        CREATE INDEX idx_event_outbox_lease
            ON event_outbox(status, lease_expires_at);

        -- Stage asks are system-generated and can be replayed by outbox/reaction
        -- recovery.  Existing duplicate causation values are preserved but made
        -- distinct before creating the partial unique index.
        UPDATE deliveries
           SET causation_id = causation_id || ':duplicate:' || id
         WHERE causation_id IS NOT NULL
           AND id NOT IN (
               SELECT MIN(id) FROM deliveries
               WHERE causation_id IS NOT NULL
               GROUP BY causation_id
           );
        CREATE UNIQUE INDEX idx_deliveries_causation_id
            ON deliveries(causation_id) WHERE causation_id IS NOT NULL;
        COMMIT;
    """),
    (
        41,
        """
        BEGIN;
        -- Runtime-derived execution identity for a worker turn.  These are
        -- audit/projection columns; assignment lifecycle remains owned by the
        -- stage/delivery state machines rather than a second registry.
        ALTER TABLE turns ADD COLUMN execution_context_json TEXT;
        ALTER TABLE stage_events ADD COLUMN turn_id TEXT;
        ALTER TABLE stage_events ADD COLUMN assignment_id TEXT;
        ALTER TABLE stage_events ADD COLUMN attempt_id TEXT;
        ALTER TABLE stage_events ADD COLUMN policy_hash TEXT;
        CREATE INDEX IF NOT EXISTS idx_stage_events_turn
            ON stage_events(turn_id);
        CREATE INDEX IF NOT EXISTS idx_stage_events_assignment
            ON stage_events(assignment_id);
        COMMIT;
    """),
    (
        42,
        """
        BEGIN;
        ALTER TABLE agents ADD COLUMN execution_mode TEXT NOT NULL DEFAULT 'agent';
        ALTER TABLE agents ADD COLUMN reviewer_slot TEXT NOT NULL DEFAULT '';
        COMMIT;
    """),
    (
        43,
        """
        BEGIN;
        CREATE TABLE IF NOT EXISTS group_review_rounds (
            id TEXT PRIMARY KEY,
            group_id TEXT NOT NULL,
            task_id TEXT NOT NULL DEFAULT '',
            round_no INTEGER NOT NULL DEFAULT 0,
            worker_session_id TEXT,
            worker_turn_id TEXT,
            evidence_hash TEXT NOT NULL DEFAULT '',
            evidence_json TEXT NOT NULL DEFAULT '{}',
            decision TEXT NOT NULL DEFAULT 'pending',
            decision_json TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'pending',
            error TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_group_review_rounds_group
            ON group_review_rounds(group_id, round_no, created_at);

        CREATE TABLE IF NOT EXISTS group_review_reports (
            id TEXT PRIMARY KEY,
            round_id TEXT NOT NULL,
            group_id TEXT NOT NULL,
            reviewer_slot TEXT NOT NULL CHECK(reviewer_slot IN ('reviewer_a','reviewer_b')),
            reviewer_session_id TEXT,
            verdict TEXT NOT NULL DEFAULT 'INVALID',
            findings_json TEXT NOT NULL DEFAULT '[]',
            summary TEXT NOT NULL DEFAULT '',
            raw_json TEXT NOT NULL DEFAULT '{}',
            error TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            UNIQUE(round_id, reviewer_slot)
        );
        CREATE INDEX IF NOT EXISTS idx_group_review_reports_round
            ON group_review_reports(round_id, reviewer_slot);
        COMMIT;
    """),
]


@dataclass(frozen=True)
class MigrationResult:
    from_version: int
    to_version: int
    applied: list[int]


def current_version(db: Database) -> int:
    row = db.query_one("SELECT name FROM sqlite_master WHERE type='table' AND name='schema_migrations'")
    if row is None:
        return 0
    value = db.scalar("SELECT COALESCE(MAX(version), 0) FROM schema_migrations")
    return int(value or 0)


def apply_migrations(db: Database) -> MigrationResult:
    start = current_version(db)
    applied: list[int] = []
    for version, script in sorted(MIGRATIONS, key=lambda item: item[0]):
        if version <= start:
            continue
        with db.transaction() as conn:
            conn.executescript(script)
            conn.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (?, datetime('now'))",
                (version,),
            )
            applied.append(version)
    return MigrationResult(from_version=start, to_version=current_version(db), applied=applied)
