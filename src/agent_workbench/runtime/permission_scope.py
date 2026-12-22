"""Permission scope model and runtime enforcement helpers (Phase 1b).

``permission_grants.scope_json`` semantics:
- ``NULL`` (or Python ``None``): full-workspace grant, backwards compatible with
  legacy broad grants and legacy session boolean permissions.
- non-null object: ``{"paths": ["docs/**", "src/foo.py"], "workspace_path": "..."}``.
  Paths are workspace-relative; a pattern without wildcards also covers its
  directory subtree. Any malformed scope fails closed.

``effective_thinking`` style rule: permission decisions here reflect what the
tool layer will actually enforce, not merely the user's intent.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_ALLOWED_SCOPE_KEYS = frozenset({"paths", "workspace_path"})


@dataclass(frozen=True)
class PermissionDecision:
    allowed: bool
    grant_id: str | None = None
    restricted: bool = False
    reason: str = ""
    grant_revoked_mid_turn: bool = False
    expired: bool = False


def _normcase(value: str) -> str:
    return os.path.normcase(value) if os.name == "nt" else value


def _resolved_path(value: str | Path) -> str:
    try:
        return str(Path(value).expanduser().resolve(strict=False))
    except OSError:
        return str(Path(value).expanduser())


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def grant_is_active(grant: dict[str, Any], *, now: str | datetime | None = None) -> bool:
    if grant.get("revoked_at"):
        return False
    expires = parse_time(grant.get("expires_at"))
    if expires is None:
        return True
    current = now if isinstance(now, datetime) else parse_time(now or now_iso())
    if current is None:
        return False
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return expires > current


def normalize_scope_path(raw: Any) -> str:
    if not isinstance(raw, str):
        raise ValueError("scope.paths 里的路径必须是字符串")
    text = raw.strip().replace("\\", "/")
    if not text:
        raise ValueError("scope 路径不能为空")
    if text.startswith("/") or text.startswith("~") or text.startswith("//"):
        raise ValueError(f"scope 路径必须是工作区相对路径：{raw}")
    if re.match(r"^[A-Za-z]:", text):
        raise ValueError(f"scope 路径必须是工作区相对路径：{raw}")
    if "\x00" in text:
        raise ValueError("scope 路径包含非法字符")
    parts = [part for part in text.split("/") if part not in ("", ".")]
    if not parts:
        raise ValueError(f"scope 路径不能是工作区根：{raw}")
    if any(part == ".." for part in parts):
        raise ValueError(f"scope 路径不能包含 ..：{raw}")
    return "/".join(parts)


def normalize_scope(scope: Any, *, workspace_root: Path | str | None = None) -> dict[str, Any] | None:
    """Validate and normalize a scope object; None stays None (full workspace).

    Raises ValueError for malformed scopes so callers never silently broaden a
    request into a full grant.
    """
    if scope is None:
        return None
    if not isinstance(scope, dict):
        raise ValueError("scope 必须是对象（例如 {\"paths\":[\"docs/**\"]}）")
    unknown = set(scope) - _ALLOWED_SCOPE_KEYS
    if unknown:
        raise ValueError(f"scope 含未知字段：{', '.join(sorted(str(k) for k in unknown))}")
    raw_paths = scope.get("paths")
    if not isinstance(raw_paths, (list, tuple)) or not raw_paths:
        raise ValueError("scope.paths 必须是非空路径数组")
    paths: list[str] = []
    for item in raw_paths:
        normalized = normalize_scope_path(item)
        if normalized not in paths:
            paths.append(normalized)
    workspace_path = scope.get("workspace_path")
    normalized_workspace: str | None = None
    if workspace_path is not None:
        if not isinstance(workspace_path, str) or not workspace_path.strip():
            raise ValueError("scope.workspace_path 必须是非空字符串")
        normalized_workspace = workspace_path.strip()
        if workspace_root is not None:
            left = _normcase(_resolved_path(normalized_workspace))
            right = _normcase(_resolved_path(workspace_root))
            if left != right:
                raise ValueError("scope.workspace_path 与申请会话的工作区不一致")
    result: dict[str, Any] = {"paths": paths}
    if normalized_workspace is not None:
        result["workspace_path"] = normalized_workspace
    return result


def scope_workspace_matches(scope: dict[str, Any], workspace_root: Path | str | None) -> bool:
    workspace_path = scope.get("workspace_path")
    if workspace_path is None:
        return True
    if workspace_root is None:
        return False
    return _normcase(_resolved_path(str(workspace_path))) == _normcase(_resolved_path(workspace_root))


def _glob_regex(pattern: str, *, case_insensitive: bool) -> re.Pattern[str]:
    out: list[str] = []
    index = 0
    length = len(pattern)
    while index < length:
        char = pattern[index]
        if char == "*":
            if index + 1 < length and pattern[index + 1] == "*":
                if index + 2 < length and pattern[index + 2] == "/":
                    out.append("(?:.*/)?")
                    index += 3
                    continue
                out.append(".*")
                index += 2
                continue
            out.append("[^/]*")
            index += 1
            continue
        if char == "?":
            out.append("[^/]")
            index += 1
            continue
        out.append(re.escape(char))
        index += 1
    flags = re.IGNORECASE if case_insensitive else 0
    return re.compile("^" + "".join(out) + "$", flags)


def _pattern_matches(pattern: str, rel_path: str) -> bool:
    case_insensitive = os.name == "nt"
    fold = (lambda value: value.lower()) if case_insensitive else (lambda value: value)
    candidate = fold(rel_path.replace("\\", "/").strip("/"))
    pattern_norm = fold(pattern.replace("\\", "/").rstrip("/"))
    if not pattern_norm:
        return False
    if pattern_norm in ("*", "**"):
        return True
    if pattern_norm.endswith("/**"):
        prefix = pattern_norm[:-3].rstrip("/")
        return candidate == prefix or candidate.startswith(prefix + "/")
    if any(token in pattern_norm for token in ("*", "?", "[")):
        return bool(_glob_regex(pattern_norm, case_insensitive=case_insensitive).match(candidate))
    return candidate == pattern_norm or candidate.startswith(pattern_norm + "/")


def scope_allows_path(
    scope: Any,
    rel_path: str,
    *,
    workspace_root: Path | str | None = None,
) -> bool:
    """Return True only when ``rel_path`` is inside the normalized scope."""
    if scope is None:
        return True
    try:
        normalized = normalize_scope(scope)
    except ValueError:
        return False
    if normalized is None:
        return True
    if not scope_workspace_matches(normalized, workspace_root):
        return False
    relative = rel_path.replace("\\", "/").strip("/")
    if not relative or relative == "." or relative.startswith(".."):
        return False
    return any(_pattern_matches(pattern, relative) for pattern in normalized["paths"])


def relative_to_workspace(root: Path, target: Path) -> str | None:
    try:
        rel = os.path.relpath(str(target.resolve()), str(root.resolve()))
    except (OSError, ValueError):
        return None
    posix = rel.replace("\\", "/")
    if posix == "." or posix == ".." or posix.startswith("../"):
        return None
    return posix


def _grant_reason(permission: str) -> str:
    labels = {"read": "读取", "write": "写入", "terminal": "终端", "dangerous": "危险操作"}
    return labels.get(permission, permission)


def resolve_permission_decision(
    *,
    permission_repo: Any | None,
    session_repo: Any | None,
    session_id: str,
    permission: str,
    session_flag: bool,
    workspace_root: Path | str | None,
    target: Path | None = None,
    operation: str = "path",
    now: str | None = None,
) -> PermissionDecision:
    """Resolve whether a tool call is authorized under the current DB state.

    Checks are intentionally live (not cached at turn start) so revoking or
    expiring a grant takes effect on the next tool call in the same turn.
    """
    label = _grant_reason(permission)
    if not session_flag:
        return PermissionDecision(False, reason=f"当前会话未开启{label}权限")
    if permission_repo is None:
        # Unit-test / legacy callers without a repository keep old boolean semantics.
        return PermissionDecision(True, restricted=False)

    try:
        all_grants = [
            grant for grant in permission_repo.list_grants(session_id)
            if grant.get("permission") == permission
        ]
    except Exception:  # noqa: BLE001 - fail closed if grant store is unavailable
        return PermissionDecision(False, reason="权限数据读取失败，拒绝执行")

    live_flag = bool(session_flag)
    if session_repo is not None:
        try:
            live_session = session_repo.get(session_id)
        except Exception:  # noqa: BLE001
            live_session = None
        if live_session is not None:
            live_flag = bool((live_session.permissions or {}).get(permission, False))
    now_value = now or now_iso()
    active = [grant for grant in all_grants if grant_is_active(grant, now=now_value)]
    if not active:
        if all_grants:
            latest = all_grants[-1]
            revoked = [grant for grant in all_grants if grant.get("revoked_at")]
            expired_grants = [
                grant for grant in all_grants
                if not grant.get("revoked_at")
                and grant.get("expires_at")
                and parse_time(grant.get("expires_at"))
                and parse_time(now_value)
                and parse_time(grant.get("expires_at")) <= parse_time(now_value)
            ]
            if revoked:
                return PermissionDecision(
                    False,
                    grant_id=(revoked[-1].get("id") or latest.get("id")),
                    reason=f"授权已在回合中途被撤销（grant_revoked_mid_turn）：{label}",
                    grant_revoked_mid_turn=not live_flag,
                )
            if expired_grants:
                return PermissionDecision(
                    False,
                    grant_id=(expired_grants[-1].get("id") or latest.get("id")),
                    reason=f"{label}授权已过期，拒绝执行",
                    expired=True,
                )
            return PermissionDecision(
                False,
                grant_id=latest.get("id"),
                reason=f"{label}授权已撤销且无有效授权，拒绝执行",
            )
        # No grant rows at all: legacy/manual/group-policy boolean means broad workspace.
        # This also keeps group_tool_policy permission amplification working.
        return PermissionDecision(True, restricted=False)

    broad = next((grant for grant in active if grant.get("scope") is None), None)
    if broad is not None:
        return PermissionDecision(True, grant_id=broad.get("id"), restricted=False)

    # Only scoped grants remain.
    restricted_reason = (
        f"受限 scope 授权不允许执行终端命令（{label}）：命令可写入任意路径，无法可靠约束"
        if operation == "terminal"
        else f"{label}受限 scope 未覆盖目标路径"
    )
    if operation == "terminal":
        first = active[0]
        return PermissionDecision(
            False, grant_id=first.get("id"), restricted=True, reason=restricted_reason,
        )
    if target is None:
        return PermissionDecision(
            False, grant_id=active[0].get("id"), restricted=True, reason=restricted_reason,
        )
    if workspace_root is None:
        return PermissionDecision(False, restricted=True, reason="缺少工作区，无法校验 scope")
    rel = relative_to_workspace(Path(workspace_root), Path(target))
    if rel is None:
        return PermissionDecision(
            False, grant_id=active[0].get("id"), restricted=True,
            reason=f"路径不在授权工作区内：{target}",
        )
    for grant in active:
        if scope_allows_path(grant.get("scope"), rel, workspace_root=workspace_root):
            return PermissionDecision(
                True, grant_id=grant.get("id"), restricted=True,
            )
    return PermissionDecision(
        False,
        grant_id=active[0].get("id") if len(active) == 1 else None,
        restricted=True,
        reason=f"{label}受限 scope 不包含路径：{rel}",
    )