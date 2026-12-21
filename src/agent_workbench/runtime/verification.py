"""Verifier role helpers: read-only command whitelist, baseline hashing, verdict rules.

Pure functions only (no DB access), shared by tools/meta_tools.py and
runtime/task_planning.py so object authority and the verifier tool cannot drift.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

VERIFIER_TOOLS = frozenset({"read_file", "run_verification", "report_verification"})

# Read-only audit/reviewer roles outside the bound verifier flow: read + git
# inspection + whitelisted verification commands only. No write/patch/terminal.
READONLY_AUDIT_ROLES = frozenset({"verifier", "reviewer", "auditor"})
READONLY_AUDIT_TOOLS = frozenset({
    "read_file", "list_files", "search_files", "search_code", "read_symbol",
    "index_status", "git_status", "git_diff", "run_verification",
})


def is_readonly_audit_member(member_role: str | None, stage_roles: dict[str, Any] | None) -> bool:
    """Role-level isolation: audit/verifier roles are read-only by construction."""
    role = str(member_role or "").strip().lower()
    if role in READONLY_AUDIT_ROLES:
        return True
    roles = stage_roles or {}
    declared = str(roles.get("role") or roles.get("default") or "").strip().lower()
    if declared in READONLY_AUDIT_ROLES:
        return True
    values = roles.get("roles") if isinstance(roles, dict) else None
    if isinstance(values, list):
        return any(str(v).strip().lower() in READONLY_AUDIT_ROLES for v in values)
    return False

# Exact executable prefixes allowed for a read-only verifier's run_verification.
_ALLOWED_COMMAND_PREFIXES = (
    "python -m pytest",
    "pytest",
    "python -m ruff check",
    "ruff check",
    "python -m mypy",
    "mypy",
    "npx tsc --noEmit",
    "tsc --noEmit",
    "npx eslint",
    "eslint",
)
_FORBIDDEN_TOKENS = (";", "&&", "||", "|", ">", "<", "`", "$(", "\n", "\r", "&")
_SAFE_ARG = re.compile(r"^[A-Za-z0-9_./:=@,\-\[\]*]+$")


def validate_verifier_command(command: str) -> str | None:
    """Return an error string when a command is not on the verifier whitelist."""
    raw = (command or "").strip()
    if not raw:
        return "verifier 不允许空命令"
    if any(token in raw for token in _FORBIDDEN_TOKENS):
        return "verifier 命令不允许 shell 组合/重定向操作符"
    normalized = " ".join(raw.split())
    if normalized.startswith("npm "):
        return "verifier 不允许 npm test / npm run <任意脚本>，请使用显式白名单命令（pytest/ruff/mypy/tsc/eslint）"
    prefix = next((p for p in _ALLOWED_COMMAND_PREFIXES if normalized == p or normalized.startswith(p + " ")), None)
    if prefix is None:
        return "verifier 只允许 pytest / ruff / mypy / tsc / eslint 白名单命令"
    rest = normalized[len(prefix):].strip()
    if rest:
        for token in rest.split(" "):
            if not token or not _SAFE_ARG.match(token):
                return f"verifier 命令参数含非法字符：{token}"
            if token in ("--fix", "--write"):
                return f"verifier 不允许写回式参数：{token}"
    return None


def hash_baseline_paths(workspace_root: Path | None, paths: list[str]) -> dict[str, str]:
    """Hash locked baseline files (content-addressed snapshot for tamper checks)."""
    hashes: dict[str, str] = {}
    if workspace_root is None:
        return hashes
    root = Path(workspace_root).expanduser().resolve()
    for raw in paths or []:
        rel = str(raw).replace("\\", "/").strip("/")
        if not rel or rel.startswith("../") or "/../" in rel:
            continue
        candidate = (root / rel).resolve(strict=False)
        try:
            candidate.relative_to(root)
        except ValueError:
            continue
        if not candidate.exists():
            hashes[rel] = "missing"
            continue
        if candidate.is_file():
            files = [candidate]
        else:
            files = sorted(
                p for p in candidate.rglob("*")
                if p.is_file() and "__pycache__" not in p.parts and p.suffix not in (".pyc", ".pyo")
            )
        for file_path in files:
            key = file_path.relative_to(root).as_posix()
            digest = hashlib.sha256(file_path.read_bytes()).hexdigest()
            hashes[key] = digest
        if candidate.is_dir() and not files:
            hashes[rel] = "empty_dir"
    return hashes


def baseline_integrity_check(
    baseline: dict[str, Any] | None, workspace_root: Path | None,
) -> dict[str, Any] | None:
    """Compare current baseline hashes with the locked snapshot; None if no lock."""
    if not baseline:
        return None
    locked = dict(baseline.get("hashes") or {})
    paths = list(baseline.get("paths") or [])
    current = hash_baseline_paths(workspace_root, paths)
    changed = sorted(
        key for key in set(locked) | set(current)
        if locked.get(key) != current.get(key)
    )
    passed = not changed
    summary = "baseline unchanged" if passed else f"baseline modified: {', '.join(changed[:6])}"
    return {
        "name": "baseline_tests",
        "cmd": "sha256:" + ",".join(paths),
        "exit_code": 0 if passed else 1,
        "summary": summary,
        "evidence": "stage_baseline:" + str(baseline.get("stage_id") or ""),
        "changed_files": changed,
    }


def resolve_verifier_stage(stage_sync: dict[str, Any] | None, session_id: str) -> dict[str, Any] | None:
    """Pick the stage this session is bound to verify (reviewer + awaiting_review)."""
    if not stage_sync:
        return None
    awaiting = [
        proj for proj in (stage_sync.get("stages") or [])
        if proj.get("reviewer_session_id") == session_id
        and proj.get("producer_session_id") != session_id
        and proj.get("status") == "awaiting_review"
    ]
    awaiting.sort(key=lambda p: (int(p.get("seq") or 0), str(p.get("stage_id") or "")))
    return awaiting[0] if awaiting else None


def enforce_objective_verdict(
    requested: str, checks: list[dict[str, Any]],
) -> tuple[str, bool, str]:
    """exit code is authoritative: any failed hard check forbids pass."""
    failed = [str(c.get("name") or c.get("cmd") or "check") for c in checks if int(c.get("exit_code", 1)) != 0]
    objective_passed = bool(checks) and not failed
    decision = requested if requested in ("pass", "rework", "reject") else "rework"
    note = ""
    if decision == "pass" and not objective_passed:
        decision = "rework"
        note = (
            "objective checks failed; pass downgraded to rework: "
            + ", ".join(failed or ["no checks run"])
        )
    return decision, objective_passed, note