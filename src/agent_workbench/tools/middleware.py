"""Tool execution middleware, built on pydantic-ai's official Hooks capability.

Why this file exists: the official ``FileSystem`` capability owns ``read_file``
(name, schema, return text and permission semantics). Rewriting that tool would
change the tool contract, so instead we observe execution through the sanctioned
``before_tool_execute`` / ``after_tool_execute`` hooks and record what the Agent
read. Nothing here changes arguments, results, or ordering.

Only the read-ledger middleware is implemented in this phase. The
``ToolMiddleware`` shape (before / after / on_error) is the extension point
reserved for a later Hook System; no generic plugin discovery is built yet.
"""

from __future__ import annotations

import inspect
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

from pydantic_ai.capabilities import Hooks

from agent_workbench.runtime.permission_scope import (
    PermissionDecision,
    resolve_permission_decision,
)
from agent_workbench.tools.context import SessionDeps
from agent_workbench.tools.file_index import index_for

READ_TOOL = "read_file"
_SCOPED_READ_TOOLS = ("read_file", "list_files", "search_files")

# The official read_file result starts with:
#   [src/app.py | 120 lines | hash:9a1fd5560147]
_HEADER = re.compile(
    r"^\[(?P<path>.+?) \| (?P<total>\d+) lines \| hash:(?P<hash>[0-9a-fA-F]+)\]\s*$",
    re.MULTILINE,
)
_NUMBERED_LINE = re.compile(r"^\s*(?P<line>\d+)\t", re.MULTILINE)


def parse_read_result(result: Any) -> dict[str, Any] | None:
    """Extract path, version token and the line window from a read result.

    Returns ``None`` for anything that is not a regular text read (binary
    payloads, error strings), so the ledger only records real reads.
    """
    if not isinstance(result, str):
        return None
    header = _HEADER.search(result)
    if header is None:
        return None
    numbers = [int(match.group("line")) for match in _NUMBERED_LINE.finditer(result)]
    first_line = min(numbers) if numbers else 0
    last_line = max(numbers) if numbers else 0
    return {
        "path": header.group("path").replace("\\", "/"),
        "total_lines": int(header.group("total")),
        "version": header.group("hash").lower(),
        "first_line": first_line,
        "last_line": last_line,
    }


@dataclass(frozen=True)
class ToolMiddleware:
    """One tool middleware attached to named tools.

    ``after`` observes results (read ledger). ``execute`` wraps execution and
    may return a denial payload without invoking the underlying tool (Phase 1b
    read-scope enforcement). Implementations must never break a tool call.
    """

    name: str
    tools: tuple[str, ...]
    after: Callable[..., Awaitable[Any]] | None = None
    execute: Callable[..., Awaitable[Any]] | None = None


def _as_async(func: Callable[..., Any]) -> Callable[..., Awaitable[Any]]:
    if inspect.iscoroutinefunction(func):
        return func

    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        return func(*args, **kwargs)

    return wrapper


def _arg_value(args: Any, key: str) -> Any:
    if isinstance(args, dict):
        return args.get(key)
    return getattr(args, key, None)


def _path_inside(root: Path, raw: str) -> Path | None:
    try:
        root_resolved = root.resolve()
        candidate = Path(raw).expanduser() if raw else root_resolved
        if not candidate.is_absolute():
            candidate = root_resolved / candidate
        resolved = candidate.resolve(strict=False)
        common = os.path.commonpath([str(root_resolved), str(resolved)])
        if os.path.normcase(common) != os.path.normcase(str(root_resolved)):
            return None
        return resolved
    except (OSError, ValueError):
        return None


def _decision_meta(decision: PermissionDecision) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    if decision.grant_id:
        meta["grant_id"] = decision.grant_id
    if decision.grant_revoked_mid_turn:
        meta["grant_revoked_mid_turn"] = True
    return meta


def _denied_scope_payload(tool: str, decision: PermissionDecision) -> str:
    payload: dict[str, Any] = {
        "status": "denied",
        "tool": tool,
        "exit_code": None,
        "stdout": "",
        "stderr": "",
        "error": decision.reason,
        "duration_ms": 0,
    }
    payload.update(_decision_meta(decision))
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _scope_guard_middleware(deps: SessionDeps) -> ToolMiddleware:
    """Live read-scope guard for official FileSystem tools (Phase 1b)."""

    async def wrap(ctx, *, call, tool_def, args, handler):
        tool_name = str(getattr(call, "tool_name", "") or "")
        if deps.workspace_root is None:
            return await handler(args)
        target: Path | None = None
        if tool_name == READ_TOOL:
            raw_path = _arg_value(args, "path")
            if raw_path is not None:
                target = _path_inside(deps.workspace_root, str(raw_path))
                if target is None:
                    decision = PermissionDecision(False, reason="路径不在授权工作区内")
                    return _denied_scope_payload(tool_name, decision)
        # list_files / search_files: restricted read scope denies whole-workspace listing/search.
        decision = resolve_permission_decision(
            permission_repo=getattr(deps, "permission_repo", None),
            session_repo=getattr(deps, "session_repo", None),
            session_id=deps.session_id,
            permission="read",
            session_flag=bool(deps.permissions.get("read", True)),
            workspace_root=deps.workspace_root,
            target=target,
            operation="path",
        )
        if not decision.allowed:
            meta = _decision_meta(decision)
            if meta and deps.tool_grant_audit is not None:
                deps.tool_grant_audit(str(call.tool_call_id), meta)
            return _denied_scope_payload(tool_name, decision)
        meta = _decision_meta(decision)
        if meta and deps.tool_grant_audit is not None:
            deps.tool_grant_audit(str(call.tool_call_id), meta)
        return await handler(args)

    return ToolMiddleware(name="permission-scope", tools=_SCOPED_READ_TOOLS, execute=wrap)


def install(hooks: Hooks[Any], middlewares: list[ToolMiddleware]) -> Hooks[Any]:
    """Attach middlewares to an official Hooks capability."""
    for middleware in middlewares:
        for name in middleware.tools:
            if middleware.after is not None:
                callback = _as_async(middleware.after)

                @hooks.on.after_tool_execute(tools=[name])
                async def _after(ctx, *, call, tool_def, args, result, _cb=callback):
                    try:
                        return await _cb(ctx, call=call, tool_def=tool_def, args=args, result=result)
                    except Exception:  # noqa: BLE001
                        return result
            if middleware.execute is not None:
                callback = _as_async(middleware.execute)

                @hooks.on.tool_execute(tools=[name])
                async def _execute(ctx, *, call, tool_def, args, handler, _cb=callback,
                                   _name=middleware.name):
                    try:
                        return await _cb(
                            ctx, call=call, tool_def=tool_def, args=args, handler=handler,
                        )
                    except Exception:  # noqa: BLE001
                        if _name == "permission-scope":
                            # 权限护栏 fail-closed：校验异常绝不能放行工具。
                            return json.dumps({
                                "status": "denied", "tool": str(getattr(call, "tool_name", "")),
                                "exit_code": None, "stdout": "", "stderr": "",
                                "error": "权限 scope 校验异常，拒绝执行", "duration_ms": 0,
                            }, ensure_ascii=False, separators=(",", ":"))
                        return await handler(args)
    return hooks


def _read_ledger_middleware(deps: SessionDeps) -> ToolMiddleware:
    async def after(ctx, *, call, tool_def, args, result):
        parsed = parse_read_result(result)
        if parsed is None:
            return result
        root = deps.workspace_root
        if root is None:
            return result
        index = index_for(root)
        full_sha = index.file_sha256(parsed["path"]) or ""
        mtime_ns = index.file_mtime_ns(parsed["path"]) or 0
        advice = index.record_read(
            session_id=deps.session_id,
            path=parsed["path"],
            version=parsed["version"],
            first_line=parsed["first_line"],
            last_line=parsed["last_line"],
            agent_id=deps.agent_id or "",
            turn_id=deps.turn_id or "",
            full_sha256=full_sha,
            mtime_ns=mtime_ns,
        )
        advice["total_lines"] = parsed["total_lines"]
        advice["tool"] = call.tool_name
        if deps.read_advice is not None:
            deps.read_advice(advice)
        return result

    return ToolMiddleware(name="read-ledger", tools=(READ_TOOL,), after=after)


def build_tool_hooks(deps: SessionDeps) -> Hooks[Any] | None:
    """Return the hooks capability for one run, or None when nothing to do."""
    if deps.workspace_root is None:
        return None
    if not deps.permissions.get("read", True):
        return None
    hooks: Hooks[Any] = Hooks()
    install(hooks, [_scope_guard_middleware(deps), _read_ledger_middleware(deps)])
    return hooks
