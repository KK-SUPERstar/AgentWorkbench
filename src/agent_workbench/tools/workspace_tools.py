from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any

from pydantic_ai import RunContext

from agent_workbench.runtime.permission_scope import (
    PermissionDecision,
    relative_to_workspace,
    resolve_permission_decision,
    scope_allows_path,
)
from agent_workbench.runtime.verification import validate_verifier_command
from agent_workbench.tools.context import SessionDeps
from agent_workbench.tools.patch import PatchError, apply_unified_diff
from agent_workbench.utils.git_policy import git_push_denied_reason
from agent_workbench.utils.ids import new_id
from agent_workbench.utils.redact import redact

# Destructive or exfiltration-shaped commands. Terminal permission alone is not enough.
_DANGEROUS = [
    re.compile(r"(?i)\brm\s+(-[a-z]*[rf][a-z]*\s+)+"),
    re.compile(r"(?i)remove-item\b.*(-recurse|-force)"),
    re.compile(r"(?i)\bdel\s+/[fsq]"),
    re.compile(r"(?i)\b(rmdir|rd)\s+/s"),
    re.compile(r"(?i)\bformat\b"),
    re.compile(r"(?i)\bdiskpart\b"),
    re.compile(r"(?i)\breg\s+delete\b"),
    re.compile(r"(?i)\b(shutdown|reboot|halt|poweroff)\b"),
    re.compile(r"(?i)\bgit\s+push\b.*(--force|-f)\b"),
    re.compile(r"(?i)\b(curl|wget|invoke-webrequest|invoke-restmethod)\b.*(-x\s*post|--data|-d\s|--upload-file|-t\s|upload)"),
    re.compile(r"(?i)\b(scp|sftp|ftp|nc|ncat|telnet)\b"),
]


_ANSI_ESCAPE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")


def _strip_ansi(value: str) -> str:
    return _ANSI_ESCAPE.sub("", value or "")


def _json(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _denied(tool: str, reason: str, **extra: Any) -> str:
    data = {
        "status": "denied",
        "tool": tool,
        "exit_code": None,
        "stdout": "",
        "stderr": "",
        "error": reason,
        "duration_ms": 0,
    }
    if extra:
        data.update({key: value for key, value in extra.items() if value is not None})
    return _json(data)


def _error(tool: str, reason: str, duration_ms: int = 0) -> str:
    return _json({
        "status": "error",
        "tool": tool,
        "exit_code": None,
        "stdout": "",
        "stderr": "",
        "error": reason,
        "duration_ms": duration_ms,
    })


_NO_WORKSPACE_REASON = "NO_WORKSPACE: 尚未选择项目工作区，无法访问文件或执行命令"


def _no_workspace(tool: str) -> str:
    return _denied(tool, _NO_WORKSPACE_REASON)


def is_no_workspace_reason(text: str | None) -> bool:
    return "NO_WORKSPACE" in (text or "")


def _resolve_inside(root: Path, path: str | None) -> Path:
    root_resolved = root.resolve()
    candidate = Path(path).expanduser() if path else root_resolved
    if not candidate.is_absolute():
        candidate = root_resolved / candidate
    resolved = candidate.resolve(strict=False)
    try:
        common = os.path.commonpath([str(root_resolved), str(resolved)])
    except ValueError as exc:
        raise ValueError("路径不在授权工作区内") from exc
    if os.path.normcase(common) != os.path.normcase(str(root_resolved)):
        raise ValueError("路径不在授权工作区内")
    return resolved


def _truncate(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    head = max(1, limit // 3)
    tail = max(1, limit - head)
    omitted = len(text) - head - tail
    return f"{text[:head]}\n[... 省略 {omitted} 字符 ...]\n{text[-tail:]}", True


def _save_attachment(deps: SessionDeps, tool: str, content: str) -> str | None:
    if not content:
        return None
    folder = deps.attachments_dir / deps.session_id
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{tool}_{new_id('out')}.log"
    path.write_text(content, encoding="utf-8", errors="replace")
    _prune_attachments(folder, tool)
    return str(path)


def _prune_attachments(folder: Path, tool: str, keep: int = 20) -> int:
    """Keep only the newest ``keep`` attachments of one tool in a session.

    Tool outputs can be large (diffs, command logs) and the model only ever
    references the newest few; without this the attachments folder grows for
    the lifetime of the install. Pruning is best-effort and never fails a tool.
    """
    try:
        candidates = sorted(
            folder.glob(f"{tool}_*.log"),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return 0
    removed = 0
    for stale in candidates[keep:]:
        try:
            stale.unlink()
            removed += 1
        except OSError:
            continue
    return removed


def _check_dangerous(command: str, deps: SessionDeps) -> str | None:
    for pattern in _DANGEROUS:
        if pattern.search(command):
            if not deps.permissions.get("dangerous", False):
                return "命令命中危险操作模式，当前会话未开启危险操作授权"
            break
    return None


def _decision_extra(decision: PermissionDecision | None) -> dict[str, Any]:
    if decision is None:
        return {}
    extra: dict[str, Any] = {}
    if decision.grant_id:
        extra["grant_id"] = decision.grant_id
    if decision.grant_revoked_mid_turn:
        extra["grant_revoked_mid_turn"] = True
    return extra


def _permission_decision(
    deps: SessionDeps,
    permission: str,
    *,
    target: Path | None = None,
    operation: str = "path",
) -> PermissionDecision:
    return resolve_permission_decision(
        permission_repo=getattr(deps, "permission_repo", None),
        session_repo=getattr(deps, "session_repo", None),
        session_id=deps.session_id,
        permission=permission,
        session_flag=bool(deps.permissions.get(permission, False)),
        workspace_root=deps.workspace_root,
        target=target,
        operation=operation,
    )


def _patch_header_paths(patch: str) -> list[str]:
    """Extract file paths from unified-diff headers (---/+++ outside hunks)."""
    paths: list[str] = []
    in_hunk = False
    for raw in (patch or "").splitlines():
        if raw.startswith("diff --git "):
            in_hunk = False
            continue
        if raw.startswith("@@"):
            in_hunk = True
            continue
        if in_hunk:
            continue
        if raw.startswith("--- ") or raw.startswith("+++ "):
            value = raw[4:].strip()
            if not value or value.startswith("/dev/null"):
                continue
            value = value.split("\t", 1)[0].strip().strip('"')
            if value.startswith("a/") or value.startswith("b/"):
                value = value[2:]
            if value and value not in paths:
                paths.append(value)
    return paths


def _reused_result(tool: str, decision) -> str:
    """Return a recorded result without executing the tool again."""
    try:
        value = json.loads(decision.result) if decision.result else {}
    except Exception:
        value = {"stdout": decision.result or ""}
    if not isinstance(value, dict):
        value = {"stdout": str(value)}
    value.update({
        "status": value.get("status", "success"),
        "tool": tool,
        "reused": True,
        "idempotency_key": decision.key,
        "idempotency_policy": decision.policy,
    })
    return _json(value)


def _file_sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


async def _begin_effect(deps: SessionDeps, tool: str, args: dict[str, Any]):
    if deps.side_effects is None:
        return None
    return await deps.side_effects.begin(tool, args)


def _finish_effect(deps: SessionDeps, decision, result: str, status: str = "succeeded",
                   error: str | None = None) -> None:
    if deps.side_effects is not None and decision is not None:
        deps.side_effects.finish(
            decision.key, status=status, result=result[:8_000], error=error,
        )


def _shared_state_warning(deps: SessionDeps, target: Path, tool: str) -> Any | None:
    """D-3：把共享工作区写入声明给群组回调；返回冲突信息（如有）。"""
    if deps.group_file_write is None or deps.workspace_root is None:
        return None
    try:
        rel = target.resolve().relative_to(deps.workspace_root.resolve()).as_posix()
    except ValueError:
        rel = target.name
    try:
        outcome = deps.group_file_write(rel, tool)
    except Exception:  # noqa: BLE001
        return None
    if isinstance(outcome, dict) and outcome.get("conflict"):
        return outcome
    return None


def _locked_baseline_reason(deps: SessionDeps, target: Path) -> str | None:
    """Return a reason when target falls under a locked stage baseline path."""
    planning = getattr(deps, "planning", None)
    task_id = getattr(deps, "planning_task_id", None)
    root = deps.workspace_root
    if planning is None or not task_id or root is None:
        return None
    try:
        rel = target.resolve().relative_to(root.resolve()).as_posix()
    except (ValueError, OSError):
        return None
    try:
        sync = planning.get_stage_sync(task_id)
    except Exception:  # noqa: BLE001 - fail open only when planning snapshot unavailable
        return None
    repo_planning = getattr(getattr(planning, "repo", None), "planning", None)
    for stage in sync.get("stages") or []:
        paths = [str(p).replace("\\", "/").strip("/") for p in (stage.get("baseline_paths") or [])]
        if not paths or str(stage.get("status") or "") == "pending":
            continue
        if repo_planning is not None:
            try:
                if repo_planning.get_stage_baseline(str(stage.get("stage_id") or "")) is None:
                    continue
            except Exception:  # noqa: BLE001
                continue
        for raw in paths:
            if not raw:
                continue
            if rel == raw or rel.startswith(raw.rstrip("/") + "/"):
                return (
                    f"BASELINE_TESTS_LOCKED: 路径 {rel} 属于阶段 {stage.get('stage_id')} "
                    "已锁定的基线测试范围，writer 不能修改基线测试"
                )
    return None


async def write_file(ctx: RunContext[SessionDeps], path: str, content: str) -> str:
    """Write UTF-8 text to a file inside the session workspace.

    A repeated identical write in the same delivery/turn may reuse the recorded
    result, but only after re-reading the file and confirming it still contains
    exactly the requested text. A changed or missing file is written again.
    This is a local-cache guarantee, not a claim that arbitrary external systems
    are idempotent.
    """
    deps = ctx.deps
    if deps.workspace_root is None:
        return _no_workspace("write_file")
    if not deps.permissions.get("write", False):
        return _denied("write_file", "当前会话未开启写入权限")
    try:
        target = _resolve_inside(deps.workspace_root, path)
    except ValueError as exc:
        return _denied("write_file", str(exc))
    scope_decision = _permission_decision(deps, "write", target=target)
    if not scope_decision.allowed:
        return _denied("write_file", scope_decision.reason, **_decision_extra(scope_decision))
    locked_reason = _locked_baseline_reason(deps, target)
    if locked_reason:
        return _denied("write_file", locked_reason, **_decision_extra(scope_decision))
    if target.is_dir():
        return _error("write_file", f"目标是目录：{target}")

    args = {"path": path, "content": content}
    decision = await _begin_effect(deps, "write_file", args)
    if decision is not None and decision.action == "reuse":
        try:
            current = await ctx.workspace.read_text(str(target))
        except (FileNotFoundError, OSError):
            current = None
        if current == content:
            return _reused_result("write_file", decision)
        # The file was changed by another tool/process; the old success is no
        # longer a valid statement about the current file. Reopen and write.
        if deps.side_effects is not None:
            deps.side_effects.prepare_retry(
                decision.key, "缓存命中但文件内容已变化，重新写入",
            )
    if decision is not None and decision.action == "block":
        return _error("write_file", f"幂等保护阻止重复写入：{decision.reason}")

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        await ctx.workspace.write_text(str(target), content)
    except Exception as exc:  # noqa: BLE001
        message = redact(f"{type(exc).__name__}: {exc}")
        _finish_effect(deps, decision, "", status="failed", error=message)
        return _error("write_file", message)
    payload = {
        "status": "success", "tool": "write_file", "path": str(target),
        "bytes": len(content.encode("utf-8")),
    }
    if scope_decision.grant_id:
        payload["grant_id"] = scope_decision.grant_id
    conflict = _shared_state_warning(deps, target, "write_file")
    if conflict:
        payload["shared_state_conflict"] = conflict
    result = _json(payload)
    _finish_effect(deps, decision, result)
    return result


async def run_command(
    ctx: RunContext[SessionDeps],
    command: str,
    cwd: str | None = None,
    timeout: float | None = None,
    retry_safe: bool = False,
) -> str:
    """Run a shell command in the session workspace and return structured output.

    Uses PowerShell on Windows. Requires the session's terminal permission.
    Output is truncated for the model; the full log is saved as an attachment.
    `retry_safe` is advisory only. Read-only commands may be retried safely;
    arbitrary commands are blocked only when the previous attempt is still
    `started` or `uncertain`, never merely because the same command succeeded
    earlier. A successful command is always re-executed on a new call so test
    and build results are never stale.
    """
    deps = ctx.deps
    if deps.workspace_root is None:
        return _no_workspace("run_command")
    push_denied = git_push_denied_reason(command)
    if push_denied:
        return _denied("run_command", push_denied)
    if not deps.permissions.get("terminal", False):
        verifier_allowed = (
            bool(
                getattr(deps, "verifier_mode", False)
                or getattr(deps, "reviewer_gate_mode", False)
            )
            and validate_verifier_command(command) is None
        )
        if not verifier_allowed:
            return _denied("run_command", "当前会话未开启终端权限")
        terminal_decision = None
    else:
        terminal_decision = _permission_decision(
            deps, "terminal", operation="terminal",
        )
        if not terminal_decision.allowed:
            return _denied(
                "run_command", terminal_decision.reason,
                **_decision_extra(terminal_decision),
            )
    dangerous = _check_dangerous(command, deps)
    if dangerous:
        return _denied("run_command", dangerous)
    try:
        workdir = _resolve_inside(deps.workspace_root, cwd or ".")
        if not workdir.is_dir():
            return _error("run_command", f"cwd 不是目录：{workdir}")
    except ValueError as exc:
        return _denied("run_command", str(exc))

    timeout_s = float(timeout or deps.default_command_timeout)
    if timeout_s <= 0 or timeout_s > 3600:
        return _error("run_command", "timeout 必须在 (0, 3600] 秒内")

    args = {
        "command": command, "cwd": cwd, "timeout": timeout,
        "retry_safe": bool(retry_safe),
    }
    decision = await _begin_effect(deps, "run_command", args)
    if decision is not None and decision.action == "reuse":
        return _reused_result("run_command", decision)
    if decision is not None and decision.action == "block":
        return _error("run_command", f"幂等保护阻止重复执行：{decision.reason}")

    started = time.perf_counter()
    try:
        result = await ctx.workspace.run(
            command,
            shell=True,
            cwd=str(workdir),
            timeout=timeout_s,
        )
    except TimeoutError:
        elapsed = int((time.perf_counter() - started) * 1000)
        message = f"命令超时（{timeout_s:g}s）"
        _finish_effect(deps, decision, "", status="failed", error=message)
        return _json({
            "status": "error", "tool": "run_command", "exit_code": None,
            "stdout": "", "stderr": "", "error": message,
            "duration_ms": elapsed,
        })
    except Exception as exc:  # noqa: BLE001
        elapsed = int((time.perf_counter() - started) * 1000)
        message = redact(f"{type(exc).__name__}: {exc}")
        _finish_effect(deps, decision, "", status="failed", error=message)
        return _error("run_command", message, elapsed)

    elapsed = int((time.perf_counter() - started) * 1000)
    stdout_text = _strip_ansi(result.stdout)
    stderr_text = _strip_ansi(result.stderr)
    full = f"[stdout]\n{stdout_text}\n[stderr]\n{stderr_text}\n[exit code: {result.exit_code}]"
    attachment = _save_attachment(deps, "run_command", full)
    stdout, trunc_out = _truncate(stdout_text, deps.max_output_chars // 2)
    stderr, trunc_err = _truncate(stderr_text, deps.max_output_chars // 2)
    payload_data = {
        "status": "success" if result.exit_code == 0 else "error",
        "tool": "run_command",
        "exit_code": result.exit_code,
        "stdout": stdout,
        "stderr": stderr,
        "duration_ms": elapsed,
        "truncated": trunc_out or trunc_err,
        "attachment_path": attachment,
    }
    if terminal_decision is not None and terminal_decision.grant_id:
        payload_data["grant_id"] = terminal_decision.grant_id
    payload = _json(payload_data)
    _finish_effect(deps, decision, payload, status="succeeded" if result.exit_code == 0 else "failed")
    return payload


async def git_status(ctx: RunContext[SessionDeps]) -> str:
    """Return `git status --porcelain=v1 -b` for the session workspace."""
    deps = ctx.deps
    if deps.workspace_root is None:
        return _no_workspace("git_status")
    if not deps.permissions.get("read", True):
        return _denied("git_status", "当前会话未开启读取权限")
    started = time.perf_counter()
    try:
        result = await ctx.workspace.run(
            ["git", "status", "--porcelain=v1", "-b"],
            shell=False,
            cwd=str(deps.workspace_root),
            timeout=30.0,
        )
    except Exception as exc:  # noqa: BLE001
        elapsed = int((time.perf_counter() - started) * 1000)
        return _error("git_status", redact(f"{type(exc).__name__}: {exc}"), elapsed)
    elapsed = int((time.perf_counter() - started) * 1000)
    return _json({
        "status": "success" if result.exit_code == 0 else "error",
        "tool": "git_status",
        "exit_code": result.exit_code,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "duration_ms": elapsed,
    })


async def apply_patch(ctx: RunContext[SessionDeps], path: str, patch: str) -> str:
    """Apply a unified diff to a text file inside the workspace.

    Requires the session's write permission. The patch must match the current
    file exactly; a mismatch aborts without writing.
    """
    deps = ctx.deps
    if deps.workspace_root is None:
        return _no_workspace("apply_patch")
    if not deps.permissions.get("write", False):
        return _denied("apply_patch", "当前会话未开启写入权限")
    try:
        target = _resolve_inside(deps.workspace_root, path)
    except ValueError as exc:
        return _denied("apply_patch", str(exc))
    # apply_patch 整包预检：显式目标 + diff 头里声明的每个路径都要在 scope 内，
    # 任一越界整包拒绝（不进入幂等记录、不写文件）。
    patch_targets: list[Path] = [target]
    for header_path in _patch_header_paths(patch):
        try:
            resolved = _resolve_inside(deps.workspace_root, header_path)
        except ValueError as exc:
            return _denied("apply_patch", str(exc))
        if resolved not in patch_targets:
            patch_targets.append(resolved)
    scope_decision = None
    for candidate in patch_targets:
        candidate_decision = _permission_decision(deps, "write", target=candidate)
        if not candidate_decision.allowed:
            return _denied(
                "apply_patch", candidate_decision.reason,
                **_decision_extra(candidate_decision),
            )
        if scope_decision is None:
            scope_decision = candidate_decision
    locked_reason = _locked_baseline_reason(deps, target)
    if locked_reason:
        return _denied("apply_patch", locked_reason, **_decision_extra(scope_decision))
    if target.is_dir():
        return _error("apply_patch", f"目标是目录：{target}")

    args = {"path": path, "patch": patch}
    decision = await _begin_effect(deps, "apply_patch", args)
    if decision is not None and decision.action == "reuse":
        # A cached patch result is only valid if the file is still in the exact
        # post-patch state that was recorded. Otherwise re-apply against the
        # current file (and let the patch fail honestly on a conflict).
        try:
            cached = json.loads(decision.result) if decision.result else {}
        except Exception:
            cached = {}
        expected = cached.get("post_sha256") if isinstance(cached, dict) else None
        if expected and expected == _file_sha256(target):
            return _reused_result("apply_patch", decision)
        if deps.side_effects is not None:
            deps.side_effects.prepare_retry(
                decision.key, "缓存命中但文件状态已变化，重新校验补丁",
            )
    if decision is not None and decision.action == "block":
        return _error("apply_patch", f"幂等保护阻止重复应用：{decision.reason}")

    started = time.perf_counter()
    try:
        try:
            original = await ctx.workspace.read_text(str(target))
        except FileNotFoundError:
            if "--- /dev/null" in patch:
                original = ""
            else:
                message = f"文件不存在：{target}"
                _finish_effect(deps, decision, "", status="failed", error=message)
                return _error("apply_patch", message)
        result = apply_unified_diff(original, patch)
        await ctx.workspace.write_text(str(target), result.text)
    except PatchError as exc:
        elapsed = int((time.perf_counter() - started) * 1000)
        _finish_effect(deps, decision, "", status="failed", error=str(exc))
        return _error("apply_patch", str(exc), elapsed)
    except Exception as exc:  # noqa: BLE001
        elapsed = int((time.perf_counter() - started) * 1000)
        message = redact(f"{type(exc).__name__}: {exc}")
        _finish_effect(deps, decision, "", status="failed", error=message)
        return _error("apply_patch", message, elapsed)

    elapsed = int((time.perf_counter() - started) * 1000)
    payload_dict = {
        "status": "success",
        "tool": "apply_patch",
        "path": str(target),
        "added": result.added,
        "removed": result.removed,
        "hunks": result.hunks,
        "post_sha256": _file_sha256(target),
        "duration_ms": elapsed,
    }
    if scope_decision is not None and scope_decision.grant_id:
        payload_dict["grant_id"] = scope_decision.grant_id
    conflict = _shared_state_warning(deps, target, "apply_patch")
    if conflict:
        payload_dict["shared_state_conflict"] = conflict
    payload = _json(payload_dict)
    _finish_effect(deps, decision, payload)
    return payload
