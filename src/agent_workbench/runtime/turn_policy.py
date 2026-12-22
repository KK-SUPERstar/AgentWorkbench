"""Per-turn execution policy shared by every Agent adapter.

The session's stored permissions are only the static configuration.  A turn can
be narrowed by stage gates, group tool policy, plan approval or a fail-closed
security error.  Adapters must therefore resolve permissions through this
module instead of reading ``session.permissions`` directly.

This is still a logical in-process boundary.  Native adapters that can spawn an
unrestricted shell need OS/process isolation (or must not be assigned to gates
that require the AW tool layer); see ``GATE_CAPABLE_ADAPTER_TYPES``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

# Adapter routes that actually receive AW's stage protocol tools and enforce
# tool-level deny lists.  Codex Native has its own shell/patch/MCP runtime, and
# Web Agent's local bridge currently exposes only basic file/shell tools.  They
# cannot safely sign an AW review/completion gate until a hard sandbox and the
# gate protocol are implemented for that route.
GATE_CAPABLE_ADAPTER_TYPES = frozenset({"pydantic_ai"})

READ_ONLY_PERMISSIONS = MappingProxyType({
    "read": True,
    "write": False,
    "terminal": False,
    "dangerous": False,
})

# Tool names denied when a turn policy is read-only.  The registry and each
# adapter should treat this as defense in depth; the permission booleans remain
# the stable cross-adapter contract.
READ_ONLY_DENIED_TOOLS = (
    "write_file",
    "apply_patch",
    "run_command",
    "run_terminal",
    "execute_shell",
)

# Gate/approval sessions receive the narrower historical tool deny set.  The
# broader fail-closed set is reserved for undecidable security state.
GATE_READ_ONLY_DENIED_TOOLS = (
    "write_file",
    "apply_patch",
    "run_command",
)


def normalize_permissions(raw: Mapping[str, Any] | dict[str, Any] | None) -> dict[str, bool]:
    source = raw or {}
    return {
        "read": bool(source.get("read", True)),
        "write": bool(source.get("write", False)),
        "terminal": bool(source.get("terminal", False)),
        "dangerous": bool(source.get("dangerous", False)),
    }


def deep_freeze(value: Any) -> Any:
    """Recursively freeze plain policy containers.

    The policy object crosses module boundaries and is often stored as nested
    JSON.  A top-level frozen dataclass or mapping proxy alone would still allow
    ``policy["deny"].append(...)``; this helper closes that mutation path for
    dict/list/set containers while leaving immutable scalars untouched.
    """

    if isinstance(value, dict):
        return MappingProxyType({str(k): deep_freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(deep_freeze(item) for item in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(deep_freeze(item) for item in value)
    return value


def immutable_permissions(raw: dict[str, Any] | None) -> MappingProxyType:
    """Return a deeply immutable permission snapshot."""

    return deep_freeze(normalize_permissions(raw))


def _tool_name_list(value: Any) -> list[str]:
    if not value:
        return []
    if isinstance(value, str):
        return [value]
    return [str(item) for item in value]


def _union_tools(*layers: Any) -> tuple[str, ...]:
    result: list[str] = []
    seen: set[str] = set()
    for layer in layers:
        for tool in _tool_name_list(layer):
            if tool not in seen:
                seen.add(tool)
                result.append(tool)
    return tuple(result)


def policy_hash(
    permissions: dict[str, Any] | None,
    *,
    allow_tools: list[str] | tuple[str, ...] | set[str] | None = None,
    deny_tools: list[str] | tuple[str, ...] | set[str] | None = None,
    gate_role: str | None = None,
    adapter_type: str | None = None,
    security_fail_closed: bool = False,
) -> str:
    """Stable hash for the effective turn authorization snapshot."""

    payload = {
        "permissions": normalize_permissions(permissions),
        "allow_tools": sorted(str(x) for x in (allow_tools or [])),
        "deny_tools": sorted(str(x) for x in (deny_tools or [])),
        "gate_role": str(gate_role or ""),
        "adapter_type": str(adapter_type or ""),
        "security_fail_closed": bool(security_fail_closed),
    }
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:20]


def turn_permissions(session: Any = None, deps: Any = None) -> dict[str, bool]:
    """Return the effective permissions for one turn.

    ``SessionDeps.permissions`` is computed by ExecutionPipeline and already
    includes group/stage narrowing.  When an adapter is constructed outside a
    pipeline (unit tests, legacy callers), fall back to the session policy.
    """

    effective = getattr(deps, "permissions", None)
    if isinstance(effective, Mapping):
        return normalize_permissions(effective)
    return normalize_permissions(getattr(session, "permissions", None))


def fail_closed_permissions() -> dict[str, bool]:
    """Policy used when gate/security state cannot be determined."""

    return dict(READ_ONLY_PERMISSIONS)


def _restricted_tool_policy(
    policy: dict[str, Any] | None,
    permissions: dict[str, bool],
    denied_tools: tuple[str, ...],
    *,
    security_fail_closed: bool = False,
) -> dict[str, Any]:
    merged_deny = _union_tools((policy or {}).get("deny"), denied_tools)
    result = {
        **(policy or {}),
        "permissions": dict(permissions),
        # Restricted gate contexts do not inherit a broader tool allow-list.
        "allow": (),
        "deny": merged_deny,
    }
    if security_fail_closed:
        result["security_fail_closed"] = True
    return result


def resolve_turn_authorization(
    *,
    base_permissions: dict[str, Any] | None,
    group_tool_policy: dict[str, Any] | None,
    gate_role: str | None,
    plan_approver_mode: bool,
    audit_readonly_member: bool,
    security_unavailable: bool,
) -> tuple[MappingProxyType, MappingProxyType | None, bool]:
    """Resolve the final turn authorization from all runtime policy layers.

    The precedence is intentionally explicit: gate/approval/audit roles narrow
    the turn, and an unavailable security context always fails closed.  Group
    policy may grant ordinary collaboration capabilities but cannot override
    those mandatory restrictions.
    """

    merged_permissions = normalize_permissions(base_permissions)
    policy: dict[str, Any] | None = (
        dict(group_tool_policy) if group_tool_policy is not None else None
    )
    audit_readonly = False
    readonly_permissions = fail_closed_permissions()

    if group_tool_policy:
        for key, value in (group_tool_policy.get("permissions") or {}).items():
            merged_permissions[str(key)] = bool(value)

    if gate_role in {"legacy", "reviewer", "verifier"}:
        # Reviewer A / Verifier B / legacy verifier are read-only; verification
        # tools are exposed through their own explicit tool allow-list.
        merged_permissions = readonly_permissions
        policy = _restricted_tool_policy(policy, merged_permissions, GATE_READ_ONLY_DENIED_TOOLS)
    elif plan_approver_mode:
        audit_readonly = True
        merged_permissions = readonly_permissions
        policy = _restricted_tool_policy(policy, merged_permissions, GATE_READ_ONLY_DENIED_TOOLS)
    elif audit_readonly_member:
        audit_readonly = True
        merged_permissions = readonly_permissions
        policy = _restricted_tool_policy(policy, merged_permissions, GATE_READ_ONLY_DENIED_TOOLS)

    if security_unavailable:
        merged_permissions = readonly_permissions
        policy = _restricted_tool_policy(
            policy,
            merged_permissions,
            READ_ONLY_DENIED_TOOLS,
            security_fail_closed=True,
        )

    return (
        deep_freeze(merged_permissions),
        deep_freeze(policy) if policy is not None else None,
        audit_readonly,
    )


def gate_capable(adapter_type: str | None, gate_role: str | None = None) -> bool:
    """Whether an adapter can be bound to an AW review/verification gate.

    Producer turns are not restricted by this check because they may use
    adapter-native execution under their normal permissions.  Gate roles need
    deterministic AW protocol tools and enforceable deny rules.
    """

    role = str(gate_role or "").strip().lower()
    if role not in {"reviewer", "verifier", "legacy"}:
        return True
    return str(adapter_type or "pydantic_ai").strip().lower() in GATE_CAPABLE_ADAPTER_TYPES


def gate_capability_error(
    *,
    stage_id: str,
    session_id: str,
    adapter_type: str | None,
    gate_role: str,
) -> str | None:
    if gate_capable(adapter_type, gate_role):
        return None
    sid = stage_id or "-"
    return (
        f"阶段 {sid} 的 {gate_role} 会话 {session_id} 使用 {adapter_type or 'unknown'} 适配器；"
        "该适配器尚未提供可验证的阶段签字工具与硬执行隔离，不能承担审核/验收关口。"
        "请改用 API Agent（pydantic_ai）审核会话，或先为该适配器接入进程级沙箱和关口工具。"
    )
