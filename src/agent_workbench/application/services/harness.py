"""Harness governance reads: tool capabilities, index status, turn errors.

First real slice of R2.1. Only read-only methods moved; no SQL moved yet
(``list_turn_errors`` stays in ``service.py`` until R2.3 owns the query).
"""

from __future__ import annotations

import dataclasses
from typing import Any

from agent_workbench.application.service_base import ServiceBase
from agent_workbench.tools.registry import default_registry

_GUARD_INT_BOUNDS = {
    "repeat_tool_threshold": (1, 1000),
    "repeat_window": (1, 86_400),
}
_GUARD_BOOL_KEYS = {"enabled", "checkpoints_enabled"}


def _validate_guard_changes(changes: dict[str, Any]) -> None:
    for key, value in changes.items():
        if key not in _GUARD_BOOL_KEYS and key not in _GUARD_INT_BOUNDS:
            continue
        if key in _GUARD_BOOL_KEYS:
            if not isinstance(value, bool):
                raise ValueError(f"Guard 设置 {key} 必须是布尔值")
            continue
        low, high = _GUARD_INT_BOUNDS[key]
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"Guard 设置 {key} 必须是整数")
        if value < low or value > high:
            raise ValueError(f"Guard 设置 {key} 必须在 {low}..{high} 之间")


class HarnessService(ServiceBase):
    """Engine capability surface consumed by the Flutter harness pages."""

    domain = "harness"

    def harness_tool_capabilities(self) -> dict[str, Any]:
        """Registered tools and sources, with executability kept explicit.

        The UI must never present a registered-but-unavailable source as a
        working switch, so counts are computed separately and every row keeps
        its own ``executable`` flag and ``boundary`` text.
        """
        registry = default_registry()
        tools = registry.describe()
        sources = [dataclasses.asdict(source) for source in registry.sources()]
        executable = [tool for tool in tools if tool["executable"]]
        return {
            "items": tools,
            "sources": sources,
            "counts": {
                "registered": len(tools),
                "executable": len(executable),
                "local_executable": sum(1 for tool in executable if tool["source"] == "local"),
                "sources": len(sources),
                "unavailable_sources": sum(1 for source in sources if not source["executable"]),
            },
        }

    def harness_index_status(self, session_id: str) -> dict[str, Any]:
        """Index coverage plus live build state for one session's workspace."""
        from agent_workbench.tools.file_index import index_for

        session = self.repo.sessions.get(session_id)
        if session is None:
            raise KeyError(f"session not found: {session_id}")
        workspace = session.workspace_path
        if not workspace:
            return {
                "available": False,
                "reason": "workspace_not_set",
                "session_id": session_id,
                "index": None,
                "build": None,
            }
        index = index_for(workspace)
        status = index.status()
        return {
            "available": True,
            "session_id": session_id,
            "workspace": workspace,
            "index": status,
            "build": self.runtime.index_builder.state_for(workspace),
        }

    def latest_turn_error(self, session_id: str) -> dict[str, Any] | None:
        return self.repo.turn_errors.latest_for_session(session_id)


    # ---- H1: budget aggregation, guard diagnostics, per-engine settings ---
    # Read-only statistics and diagnostics. These carry no memory body; any
    # tool argument embedded in detail_json was redacted before persistence.

    def harness_budget_summary(
        self, scope_kind: str, scope_id: str, *, since: str | None = None,
    ) -> dict[str, Any]:
        from agent_workbench.runtime.budget import UsageAggregationService

        return UsageAggregationService(self.repo).usage_summary(scope_kind, scope_id, since=since)

    def harness_usage_by(
        self, scope_kind: str, scope_id: str, *,
        group_by: str = "provider", since: str | None = None,
    ) -> dict[str, dict[str, Any]]:
        from agent_workbench.runtime.budget import UsageAggregationService

        return UsageAggregationService(self.repo).usage_by(
            scope_kind, scope_id, group_by=group_by, since=since,
        )

    def harness_guard_events(
        self, session_id: str | None = None, turn_id: str | None = None, limit: int = 200,
    ) -> list[dict[str, Any]]:
        return self.repo.harness.guard_events(
            session_id=session_id, turn_id=turn_id, limit=limit
        )

    def harness_guard_settings(self) -> dict[str, Any]:
        """Guard thresholds as surfaced to diagnostics; persisted under engine `guard`."""
        stored = self.harness_settings_get("guard")
        policy = stored.get("policy") if isinstance(stored, dict) else None
        if not isinstance(policy, dict):
            policy = stored or {}
        defaults = {
            "enabled": True,
            "checkpoints_enabled": True,
            "max_steps": 0,
            "repeat_tool_threshold": 3,
            "no_progress_turns": 0,
            "repeat_window": 12,
        }
        defaults.update(policy)
        # Historical installations may still persist max_steps=40 and a
        # no-progress streak. Both limits are retired; always surface the
        # effective unlimited policy instead of a misleading saved value.
        defaults["max_steps"] = 0
        defaults["no_progress_turns"] = 0
        return defaults

    def update_harness_guard_settings(self, **changes: Any) -> dict[str, Any]:
        allowed = {
            "enabled", "checkpoints_enabled",
            "repeat_tool_threshold", "repeat_window",
        }
        unknown = sorted(key for key in changes if key not in allowed)
        if unknown:
            raise ValueError(f"未知 Guard 设置项：{', '.join(unknown)}")
        _validate_guard_changes(changes)
        current = self.harness_guard_settings()
        for key, value in changes.items():
            current[key] = value
        self.harness_settings_set("guard", "policy", current)
        return self.harness_guard_settings()

    def harness_settings_get(self, engine: str) -> dict[str, Any]:
        return self.repo.harness.settings(engine)

    def harness_settings_set(self, engine: str, key: str, value: Any) -> None:
        if engine == "guard":
            if key != "policy":
                raise ValueError("Guard 设置仅支持 policy")
            if not isinstance(value, dict):
                raise ValueError("Guard policy 必须是对象")
            _validate_guard_changes({
                k: v for k, v in value.items()
                if k in _GUARD_BOOL_KEYS or k in _GUARD_INT_BOUNDS
            })
        self.repo.harness.set_setting(engine, key, value)

    def record_usage(
        self,
        *,
        session_id: str,
        provider: str | None = None,
        model: str | None = None,
        usage: dict[str, Any] | None = None,
        task_id: str | None = None,
    ) -> None:
        """Persist one real usage record under session / provider / model scopes.

        No usage at all means no row: empty or missing usage must not produce a
        fabricated zero record. The same run is projected onto every dimension
        the entities carry; aggregation stays in the query layer.
        """
        if not usage:
            return
        from agent_workbench.runtime.budget import UsageAggregationService

        svc = UsageAggregationService(self.repo)
        svc.record_usage(
            scope_kind="session", scope_id=session_id, session_id=session_id,
            task_id=task_id, provider=provider, model=model, usage=usage,
        )
        if provider:
            svc.record_usage(
                scope_kind="provider", scope_id=provider, session_id=session_id,
                task_id=task_id, provider=provider, model=model, usage=usage,
            )
        if provider and model:
            svc.record_usage(
                scope_kind="model", scope_id=f"{provider}:{model}", session_id=session_id,
                task_id=task_id, provider=provider, model=model, usage=usage,
            )

    def list_turn_errors(self, session_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, int(limit))
        if session_id:
            return self.repo.turn_errors.list_recent_for_session(session_id, limit)
        return self.repo.turn_errors.list_recent(limit)
