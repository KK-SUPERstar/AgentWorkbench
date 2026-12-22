"""Native agent adapter backed by the official Codex app-server.

This is the "Native Agent" route: the agent is a real Codex thread, executed
by OpenAI's own runtime with its own tools (shell, apply_patch, MCP). AgentWorkbench
only speaks JSON-RPC to it, so the same session can take part in the existing
routing, task, budget, supervisor and collaboration machinery.

Account handling is deliberately split from execution: the adapter uses
whatever auth the chosen CODEX_HOME already has (shared official login or an
isolated login performed from the GUI). It never copies or prints credentials.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_workbench.adapters.base import AdapterEvent, AgentAdapter
from agent_workbench.adapters.codex_app_server import (
    POOL,
    CodexAppServerError,
    CodexAppServerProcess,
    CodexLaunchConfig,
    CodexProcessPool,
    CodexThreadRef,
)
from agent_workbench.config import app_data_dir
from agent_workbench.utils.redact import redact

TURN_TIMEOUT = 3600.0
MAX_TOOL_TEXT = 20_000


# --------------------------------------------------------------------------
# approval policy
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class CodexPolicy:
    """Maps AgentWorkbench session permissions onto Codex sandbox + approvals."""

    sandbox: str
    approval_policy: str
    allow_commands: bool
    allow_writes: bool
    allow_dangerous: bool

    @classmethod
    def from_permissions(cls, permissions: dict[str, bool] | None) -> "CodexPolicy":
        perms = permissions or {}
        writes = bool(perms.get("write"))
        terminal = bool(perms.get("terminal"))
        dangerous = bool(perms.get("dangerous"))
        if dangerous:
            sandbox = "danger-full-access"
        elif writes or terminal:
            sandbox = "workspace-write"
        else:
            sandbox = "read-only"
        return cls(
            sandbox=sandbox,
            approval_policy="on-request",
            allow_commands=terminal or dangerous,
            allow_writes=writes or dangerous,
            allow_dangerous=dangerous,
        )

    def command_decision(self) -> str:
        return "accept" if self.allow_commands else "decline"

    def file_change_decision(self) -> str:
        return "accept" if self.allow_writes else "decline"

    def permissions_response(self, params: dict[str, Any]) -> dict[str, Any]:
        requested = params.get("permissions") or {}
        file_system = requested.get("fileSystem") if isinstance(requested, dict) else None
        network = requested.get("network") if isinstance(requested, dict) else None
        if not (self.allow_writes or self.allow_commands):
            return {"permissions": {}, "scope": "turn"}
        granted: dict[str, Any] = {}
        if file_system:
            granted["fileSystem"] = file_system
        if network and self.allow_dangerous:
            granted["network"] = network
        return {"permissions": granted, "scope": "turn"}


def _summarize_command(params: dict[str, Any]) -> str:
    command = params.get("command")
    if isinstance(command, str) and command.strip():
        return command.strip().splitlines()[0][:300]
    return "(命令)"


def _summarize_file_change(params: dict[str, Any]) -> str:
    reason = params.get("reason")
    return str(reason or "修改文件")


# --------------------------------------------------------------------------
# thread persistence
# --------------------------------------------------------------------------
class CodexThreadStore:
    """Remembers which Codex thread belongs to which AgentWorkbench session."""

    def __init__(self, path: Path | None = None):
        self.path = path or (app_data_dir() / "codex_threads.json")
        self._data: dict[str, dict[str, Any]] = {}
        self._load()

    def _load(self, *, strict: bool = False) -> None:
        if not self.path.exists():
            self._data = {}
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            if strict:
                raise
            return
        if isinstance(raw, dict):
            self._data = {str(k): v for k, v in raw.items() if isinstance(v, dict)}
        elif strict:
            raise ValueError("Invalid Codex thread map")

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def get(self, session_id: str, home_key: str) -> str | None:
        item = self._data.get(session_id) or {}
        if item.get("home") != home_key:
            return None
        value = item.get("thread_id")
        return str(value) if value else None

    def set(self, session_id: str, home_key: str, thread_id: str) -> None:
        self._load(strict=True)
        self._data[session_id] = {"home": home_key, "thread_id": thread_id}
        self._save()

    def clear(self, session_id: str) -> None:
        self._load(strict=True)
        if self._data.pop(session_id, None) is not None:
            self._save()


# --------------------------------------------------------------------------
# server-request routing (approvals arrive per thread, the process is shared)
# --------------------------------------------------------------------------
_THREAD_OWNERS: dict[str, "CodexNativeAdapter"] = {}


async def dispatch_server_request(method: str, params: dict[str, Any]) -> dict[str, Any]:
    thread_id = str(params.get("threadId") or "")
    owner = _THREAD_OWNERS.get(thread_id)
    if owner is None:
        if "Approval" in method or "requestApproval" in method:
            return {"decision": "decline"}
        if method == "item/tool/requestUserInput":
            return {"answers": {}}
        raise CodexAppServerError(f"没有会话处理该 Codex 请求：{method}")
    return await owner.handle_server_request(method, params)


# --------------------------------------------------------------------------
# adapter
# --------------------------------------------------------------------------
@dataclass
class _TurnState:
    turn_id: str = ""
    done: asyncio.Event = field(default_factory=asyncio.Event)
    status: str = ""
    error: str = ""
    messages: list[str] = field(default_factory=list)
    deltas: list[str] = field(default_factory=list)
    tool_calls: int = 0
    interrupts: int = 0


class CodexNativeAdapter(AgentAdapter):
    def __init__(
        self,
        *,
        session,
        model_config=None,
        api_key: str | None = None,
        deps=None,
        conversation=None,
        inference_semaphore: asyncio.Semaphore | None = None,
        pool: CodexProcessPool | None = None,
        thread_store: CodexThreadStore | None = None,
        launch: CodexLaunchConfig | None = None,
    ):
        super().__init__()
        self.session = session
        self.model_config = model_config
        self.deps = deps
        self.semaphore = inference_semaphore
        self.pool = pool or POOL
        self.store = thread_store or CodexThreadStore()
        self._launch = launch
        self._process: CodexAppServerProcess | None = None
        self._listener = None
        self._task: asyncio.Task | None = None
        self._state = _TurnState()
        self._thread_id = ""
        self._usages: dict[str, Any] = {}
        self._last_error = ""
        self._approval_log: list[dict[str, Any]] = []
        from agent_workbench.runtime.turn_policy import turn_permissions

        self.effective_permissions = turn_permissions(session, deps)
        self.policy = CodexPolicy.from_permissions(self.effective_permissions)

    # ---- AgentAdapter ----------------------------------------------------
    async def send_message(self, message: str) -> None:
        if self._task is not None and not self._task.done():
            raise RuntimeError("该 Codex 会话已有进行中的请求")
        self._output = ""
        self._status = "running"
        self._state = _TurnState()
        self._last_error = ""
        self._task = asyncio.create_task(self._run(message), name=f"codex-{self.session.id}")

    async def wait_for_completion(self) -> None:
        if self._task is None:
            return
        await self._task

    async def get_output(self) -> str:
        if self._output:
            return self._output
        return "\n\n".join(part for part in self._state.messages if part.strip()).strip()

    async def get_status(self) -> str:
        return self._status

    @property
    def connection_state(self) -> str:
        if self._status == "completed":
            return "connected"
        if self._status == "failed":
            error = f"{self._last_error or ''} {getattr(self._state, 'error', '')}".lower()
            if any(token in error for token in (
                "login", "未登录", "登录", "401", "unauthorized", "authentication",
            )):
                return "auth_expired"
            return "disconnected"
        return "unknown"

    async def cancel(self) -> None:
        task = self._task
        if task is None or task.done():
            if self._status not in ("completed", "failed"):
                self._status = "cancelled"
            return
        if self._thread_id and self._state.turn_id and self._process is not None:
            self._state.interrupts += 1
            try:
                await self._process.request(
                    "turn/interrupt",
                    {"threadId": self._thread_id, "turnId": self._state.turn_id},
                    timeout=15,
                )
            except Exception:
                pass
            try:
                await asyncio.wait_for(self._state.done.wait(), timeout=15)
            except asyncio.TimeoutError:
                pass
        if not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        if self._status not in ("completed", "failed"):
            self._status = "cancelled"

    def usage_dict(self) -> dict[str, Any]:
        return dict(self._usages)

    def close(self) -> None:
        if self._thread_id:
            _THREAD_OWNERS.pop(self._thread_id, None)
        if self._process is not None and self._listener is not None:
            self._process.remove_listener(self._listener)
            self._listener = None

    # ---- execution -------------------------------------------------------
    def _workspace(self) -> Path | None:
        raw = getattr(self.session, "workspace_path", None)
        return Path(raw).expanduser() if raw else None

    async def _run(self, message: str) -> None:
        try:
            if self.semaphore is not None:
                async with self.semaphore:
                    await self._run_inner(message)
            else:
                await self._run_inner(message)
        except asyncio.CancelledError:
            self._status = "cancelled"
            self._emit("cancelled", message="用户取消")
            raise
        except Exception as exc:  # noqa: BLE001
            self._status = "failed"
            self._emit("failed", error=redact(f"{type(exc).__name__}: {exc}"))
            raise
        finally:
            self.close()

    async def _run_inner(self, message: str) -> None:
        if self._workspace() is None:
            reason = "未选择项目工作区：Codex 文件任务需要先选择项目文件夹"
            self._status = "failed"
            self._last_error = reason
            self._emit("error", message=reason)
            self._emit("failed", error=reason)
            return
        launch = self._launch or CodexLaunchConfig.build(cwd=str(self._workspace()))
        process = await self.pool.get(launch)
        self._process = process
        process.set_request_handler(dispatch_server_request)
        await process.initialize()

        thread = await self._ensure_thread(process)
        self._thread_id = thread.thread_id
        _THREAD_OWNERS[self._thread_id] = self
        self._emit("status", status="running", thread_id=thread.thread_id, model=thread.model)

        self._listener = self._make_listener()
        process.add_listener(self._listener)
        try:
            response = await process.request(
                "turn/start",
                {
                    "threadId": thread.thread_id,
                    "input": [{"type": "text", "text": message}],
                },
                timeout=90,
            )
            turn = response.get("turn") or {}
            self._state.turn_id = str(turn.get("id") or "")
            if not self._state.turn_id:
                raise CodexAppServerError("Codex 没有返回 turn id")
            try:
                await asyncio.wait_for(self._state.done.wait(), timeout=TURN_TIMEOUT)
            except asyncio.TimeoutError:
                await self._interrupt(process)
                raise CodexAppServerError(f"Codex 回合超过 {int(TURN_TIMEOUT)}s 未结束，已中断")

            status = self._state.status or ""
            if status == "failed":
                raise CodexAppServerError(self._state.error or self._last_error or "Codex 回合失败")
            if status == "interrupted" or self._state.interrupts:
                self._status = "cancelled"
                self._output = await self.get_output()
                self._emit("cancelled", message="用户停止")
                return
            self._output = await self.get_output()
            if not self._output.strip():
                raise CodexAppServerError("Codex 回合结束但没有返回任何消息")
            self._status = "completed"
            self._emit("completed", output=self._output, usage=self.usage_dict())
        finally:
            if self._listener is not None and self._process is not None:
                self._process.remove_listener(self._listener)
                self._listener = None
            _THREAD_OWNERS.pop(self._thread_id, None)

    async def _interrupt(self, process: CodexAppServerProcess) -> None:
        if not (self._thread_id and self._state.turn_id):
            return
        try:
            await process.request(
                "turn/interrupt",
                {"threadId": self._thread_id, "turnId": self._state.turn_id},
                timeout=15,
            )
        except Exception:
            pass

    async def _ensure_thread(self, process: CodexAppServerProcess) -> CodexThreadRef:
        home_key = f"{process.config.home_mode}:{process.config.codex_home}"
        stored = self.store.get(self.session.id, home_key)
        if stored:
            try:
                resumed = await process.request(
                    "thread/resume",
                    {"threadId": stored, "cwd": str(self._workspace())},
                    timeout=90,
                )
                thread = resumed.get("thread") or {}
                return CodexThreadRef(
                    thread_id=str(thread.get("id") or stored),
                    model=str(resumed.get("model") or thread.get("model") or ""),
                    model_provider=str(resumed.get("modelProvider") or ""),
                )
            except Exception:
                self.store.clear(self.session.id)
        started = await process.request(
            "thread/start",
            {
                "cwd": str(self._workspace()),
                "approvalPolicy": self.policy.approval_policy,
                "sandbox": self.policy.sandbox,
            },
            timeout=90,
        )
        thread = started.get("thread") or {}
        thread_id = str(thread.get("id") or "")
        if not thread_id:
            raise CodexAppServerError("Codex 没有返回 thread id")
        self.store.set(self.session.id, home_key, thread_id)
        return CodexThreadRef(
            thread_id=thread_id,
            model=str(started.get("model") or ""),
            model_provider=str(started.get("modelProvider") or ""),
        )

    # ---- notifications ---------------------------------------------------
    def _make_listener(self):
        def listener(method: str, params: dict[str, Any]) -> None:
            thread_id = str(params.get("threadId") or "")
            if thread_id and thread_id != self._thread_id:
                return
            try:
                self._on_notification(method, params)
            except Exception:
                pass

        return listener

    def _on_notification(self, method: str, params: dict[str, Any]) -> None:
        thread_id = str(params.get("threadId") or "")
        if thread_id and self._thread_id and thread_id != self._thread_id:
            return
        if method == "item/agentMessage/delta":
            delta = str(params.get("delta") or "")
            if delta:
                self._state.deltas.append(delta)
                self._emit("text_delta", text=delta)
            return
        if method == "item/started":
            self._on_item_started(params.get("item") or {})
            return
        if method == "item/completed":
            self._on_item_completed(params.get("item") or {})
            return
        if method == "turn/completed":
            turn = params.get("turn") or {}
            self._state.status = str(turn.get("status") or "")
            error = turn.get("error") or {}
            if isinstance(error, dict):
                self._state.error = str(error.get("message") or "")
            self._emit(
                "turn_completed",
                status=self._state.status,
                turn_id=str(turn.get("id") or ""),
            )
            self._state.done.set()
            return
        if method == "error":
            error = params.get("error") or {}
            message = str(error.get("message") or "")
            if message:
                self._last_error = message
            if not params.get("willRetry"):
                self._emit("warning", message=message[:800])
            return
        if method == "thread/tokenUsage/updated":
            usage = params.get("tokenUsage") or {}
            total = usage.get("total") or {}
            last = usage.get("last") or {}
            self._usages = {
                "input_tokens": int(total.get("inputTokens") or 0),
                "output_tokens": int(total.get("outputTokens") or 0),
                "cached_input_tokens": int(total.get("cachedInputTokens") or 0),
                "reasoning_tokens": int(total.get("reasoningOutputTokens") or 0),
                "turn_input_tokens": int(last.get("inputTokens") or 0),
                "turn_output_tokens": int(last.get("outputTokens") or 0),
                "requests": 1,
                "tool_calls": self._state.tool_calls,
                "cost": None,
                "provider": "codex-app-server",
            }
            return
        if method == "thread/status/changed":
            status = (params.get("status") or {}).get("type")
            if status:
                self._emit("thread_status", status=status)
            return

    def _on_item_started(self, item: dict[str, Any]) -> None:
        kind = str(item.get("type") or "")
        item_id = str(item.get("id") or "")
        if kind == "commandExecution":
            self._state.tool_calls += 1
            self._emit(
                "tool_call",
                call_id=item_id,
                tool_name="codex.shell",
                args={
                    "command": item.get("command"),
                    "cwd": item.get("cwd"),
                },
            )
        elif kind == "fileChange":
            self._state.tool_calls += 1
            self._emit(
                "tool_call",
                call_id=item_id,
                tool_name="codex.apply_patch",
                args={"changes": item.get("changes") or []},
            )
        elif kind == "mcpToolCall":
            self._state.tool_calls += 1
            self._emit(
                "tool_call",
                call_id=item_id,
                tool_name=f"codex.mcp.{item.get('server') or 'mcp'}.{item.get('tool') or 'call'}",
                args=item.get("arguments") or {},
            )
        elif kind == "webSearch":
            self._state.tool_calls += 1
            self._emit(
                "tool_call",
                call_id=item_id,
                tool_name="codex.web_search",
                args={"query": item.get("query")},
            )

    def _on_item_completed(self, item: dict[str, Any]) -> None:
        kind = str(item.get("type") or "")
        item_id = str(item.get("id") or "")
        if kind == "agentMessage":
            text = str(item.get("text") or "")
            if text.strip():
                self._state.messages.append(text)
            return
        if kind == "commandExecution":
            status = str(item.get("status") or "")
            payload = {
                "status": "success" if status == "completed" else ("denied" if status == "declined" else "error"),
                "exit_code": item.get("exitCode"),
                "stdout": (item.get("aggregatedOutput") or "")[:MAX_TOOL_TEXT],
                "command": item.get("command"),
                "duration_ms": item.get("durationMs"),
            }
            self._emit("tool_result", call_id=item_id, tool_name="codex.shell", content=json.dumps(payload, ensure_ascii=False))
            return
        if kind == "fileChange":
            status = str(item.get("status") or "")
            payload = {
                "status": "success" if status in ("applied", "completed") else "error",
                "changes": item.get("changes") or [],
            }
            self._emit(
                "tool_result",
                call_id=item_id,
                tool_name="codex.apply_patch",
                content=json.dumps(payload, ensure_ascii=False)[:MAX_TOOL_TEXT],
            )
            return
        if kind == "mcpToolCall":
            payload = {
                "status": "success" if not item.get("error") else "error",
                "result": item.get("result"),
                "error": item.get("error"),
            }
            self._emit(
                "tool_result",
                call_id=item_id,
                tool_name=f"codex.mcp.{item.get('server') or 'mcp'}.{item.get('tool') or 'call'}",
                content=json.dumps(payload, ensure_ascii=False, default=str)[:MAX_TOOL_TEXT],
            )
            return
        if kind == "webSearch":
            self._emit(
                "tool_result",
                call_id=item_id,
                tool_name="codex.web_search",
                content=json.dumps({"status": "success", "query": item.get("query")}, ensure_ascii=False),
            )

    # ---- approvals -------------------------------------------------------
    async def handle_server_request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "item/commandExecution/requestApproval":
            decision = self.policy.command_decision()
            self._audit("command", _summarize_command(params), decision)
            return {"decision": decision}
        if method == "item/fileChange/requestApproval":
            decision = self.policy.file_change_decision()
            self._audit("file_change", _summarize_file_change(params), decision)
            return {"decision": decision}
        if method == "item/permissions/requestApproval":
            response = self.policy.permissions_response(params)
            self._audit("permissions", str(params.get("reason") or "额外权限"), "granted" if response.get("permissions") else "declined")
            return response
        if method == "item/tool/requestUserInput":
            questions = params.get("questions") or []
            answers = {
                str(q.get("id")): {"answers": ["请根据现有上下文自行判断并继续，不需要等待人工输入。"]}
                for q in questions
                if isinstance(q, dict) and q.get("id")
            }
            self._audit("user_input", f"{len(answers)} 个问题", "auto_answer")
            return {"answers": answers}
        if method in ("execCommandApproval", "applyPatchApproval"):
            decision = (
                self.policy.command_decision()
                if method == "execCommandApproval"
                else self.policy.file_change_decision()
            )
            self._audit(method, str(params.get("reason") or method), decision)
            return {"decision": "approved" if decision == "accept" else "denied"}
        raise CodexAppServerError(f"未支持的 Codex 请求：{method}")

    def _audit(self, kind: str, summary: str, decision: str) -> None:
        record = {"at": time.time(), "kind": kind, "summary": summary, "decision": decision}
        self._approval_log.append(record)
        self._emit("approval", approval_kind=kind, summary=summary, decision=decision, at=record["at"])
