"""Web Agent：把"网页聊天账号"变成 Runtime 里的一等 Agent。

组合关系（不重写执行器）：
    WebAgentAdapter (AgentAdapter)
      ├─ WebBrowserPool     按账号复用 Chromium persistent context，每个会话一个 page
      ├─ WebPlaywrightAdapter  通用页面交互（输入、发送、读流式 DOM、停止）
      ├─ WebToolLoop        网页模型输出工具 JSON -> 本地执行 -> 结果回填
      └─ LocalMCPClient      stdio MCP，权限由 Session 决定

会话恢复：账号目录保存登录态，`web_sessions.json` 保存该会话上次的对话 URL；
下一轮先导航回该 URL，网页侧历史即上下文。不在本地复制网页消息。
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from typing import Any

from agent_workbench.adapters.base import AdapterNotAvailable, AgentAdapter
from agent_workbench.adapters.web_browser import WebBrowserError, WebBrowserPool
from agent_workbench.adapters.web_playwright import WebPlaywrightAdapter
from agent_workbench.adapters.web_profiles import WebAccountStore, WebSessionStore
from agent_workbench.mcp_client import LocalMCPClient
from agent_workbench.runtime.web_tool_loop import WebToolLoop
from agent_workbench.utils.redact import redact

POOL = WebBrowserPool()
_FINAL = re.compile(r"^\s*FINAL\s*[:：]\s*", re.IGNORECASE)


class WebAgentAdapter(AgentAdapter):
    def __init__(
        self,
        *,
        session,
        account_store: WebAccountStore | None = None,
        session_store: WebSessionStore | None = None,
        pool: WebBrowserPool | None = None,
        timeout_s: float = 300.0,
        max_rounds: int = 12,
        deps=None,
        **_ignored: Any,
    ):
        super().__init__()
        self.session = session
        self.accounts = account_store or WebAccountStore()
        self.sessions = session_store or WebSessionStore()
        self.pool = pool or POOL
        self.timeout_s = timeout_s
        self.max_rounds = max_rounds
        from agent_workbench.runtime.turn_policy import turn_permissions

        self.effective_permissions = turn_permissions(session, deps)
        self._task: asyncio.Task | None = None
        self._cancelled = False
        self._raw: WebPlaywrightAdapter | None = None
        self._page = None
        self._usage: dict[str, Any] = {}
        self._last_error = ""

    # ---- AgentAdapter ----------------------------------------------------
    async def send_message(self, message: str) -> None:
        if self._task is not None and not self._task.done():
            raise RuntimeError("该 Web 会话已有进行中的请求")
        self._output = ""
        self._status = "running"
        self._last_error = ""
        self._task = asyncio.create_task(self._run(message), name=f"web-{self.session.id}")

    async def wait_for_completion(self) -> None:
        if self._task is None:
            return
        await self._task

    async def get_output(self) -> str:
        return self._output

    async def get_status(self) -> str:
        return self._status

    @property
    def connection_state(self) -> str:
        raw = self._raw
        if raw is not None:
            raw_status = raw.get_status_sync() if hasattr(raw, "get_status_sync") else getattr(raw, "_status", "")
            if raw_status == "login_required":
                return "auth_expired"
            if raw_status == "failed":
                return "disconnected"
        if self._status == "completed":
            return "connected"
        if self._status == "failed":
            error = (self._last_error or "").lower()
            if any(token in error for token in ("login", "未登录", "登录", "401", "unauthorized", "authentication")):
                return "auth_expired"
            return "disconnected"
        return "unknown"

    async def cancel(self) -> None:
        self._cancelled = True
        raw = self._raw
        if raw is not None:
            try:
                await raw.cancel()
            except Exception:
                pass
        task = self._task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        if self._status not in ("completed", "failed"):
            self._status = "cancelled"
            self._emit("cancelled", message="用户取消")

    def usage_dict(self) -> dict[str, Any]:
        return dict(self._usage)

    def close(self) -> None:
        self._raw = None
        self._page = None

    # ---- execution -------------------------------------------------------
    def _account(self):
        record = self.sessions.get(self.session.id)
        account_id = record.get("account_id")
        if not account_id:
            raise AdapterNotAvailable("该 Web 会话还没有绑定账号：请在新建会话时选择 Web 账号")
        account = self.accounts.get(account_id)
        if account is None:
            raise AdapterNotAvailable(f"Web 账号不存在或已被移除：{account_id}")
        return account

    async def _run(self, message: str) -> None:
        started = time.perf_counter()
        try:
            account = self._account()
            if not self.session.workspace_path:
                missing = "未选择项目工作区：Web 文件任务需要先选择项目文件夹"
                self._status = "failed"
                self._last_error = missing
                self._emit("error", message=missing)
                self._emit("failed", error=missing)
                return
            page = await self.pool.new_page(account)
            self._page = page
            profile = account.to_web_profile()

            record = self.sessions.get(self.session.id)
            restore_url = record.get("conversation_url") or ""
            await page.goto(restore_url or profile.url, wait_until="domcontentloaded")
            raw = WebPlaywrightAdapter(profile, timeout_s=self.timeout_s)
            self._raw = raw
            await raw.attach(page)
            if not restore_url:
                await self._start_new_chat(page, profile)

            workspace = Path(self.session.workspace_path).expanduser()
            rounds: list[dict[str, Any]] = []

            async with LocalMCPClient(workspace, permissions=self.effective_permissions) as client:
                loop = WebToolLoop(
                    raw,
                    client,
                    max_rounds=self.max_rounds,
                    on_event=lambda record: self._on_tool_record(record, rounds),
                )
                result = await loop.run(message)

            self.sessions.set_conversation_url(self.session.id, page.url)
            self.accounts.touch(account.id)
            output = _FINAL.sub("", (result.final or "").strip()).strip()
            if not output:
                raise RuntimeError("网页模型没有返回可显示的结论")
            self._output = output
            self._usage = {
                "input_tokens": 0,
                "output_tokens": 0,
                "requests": len(rounds) + 1,
                "tool_calls": len(rounds),
                "cost": None,
                "provider": "web-session",
                "route": "web_playwright",
                "account": account.label,
                "rounds": len(rounds),
                "elapsed_s": round(time.perf_counter() - started, 1),
            }
            if result.status == "max_rounds":
                self._emit("warning", message=f"网页 Agent 达到 {self.max_rounds} 轮工具上限，已按当前回复收尾")
            self._status = "completed"
            self._emit("completed", output=self._output, usage=self._usage)
        except asyncio.CancelledError:
            self._status = "cancelled"
            self._emit("cancelled", message="用户取消")
            raise
        except WebBrowserError as exc:
            self._status = "failed"
            self._last_error = str(exc)
            self._emit("failed", error=redact(str(exc)))
            raise
        except Exception as exc:  # noqa: BLE001
            self._status = "failed"
            self._last_error = f"{type(exc).__name__}: {exc}"
            self._emit("failed", error=redact(self._last_error))
            raise
        finally:
            if self._raw is not None:
                try:
                    await self._raw.detach()
                except Exception:
                    pass
                self._raw = None
            if self._page is not None:
                account_id = self.sessions.get(self.session.id).get("account_id") or ""
                if account_id:
                    try:
                        await self.pool.close_page(account_id, self._page)
                    except Exception:
                        pass
                self._page = None
            self.close()

    async def _start_new_chat(self, page, profile) -> None:
        if not profile.new_chat_selector:
            return
        try:
            clicked = await page.evaluate(
                """(sel) => { const el = document.querySelector(sel); if (el) { el.click(); return true; } return false; }""",
                profile.new_chat_selector,
            )
            if clicked:
                await asyncio.sleep(0.8)
        except Exception:
            pass

    # ---- tool events -----------------------------------------------------
    def _on_tool_record(self, record: dict[str, Any], rounds: list[dict[str, Any]]) -> None:
        if record.get("type") != "tool":
            return
        rounds.append(record)
        call_id = f"web-{self.session.id}-{record.get('round')}"
        self._emit(
            "tool_call",
            call_id=call_id,
            tool_name=str(record.get("tool") or "unknown"),
            args=record.get("arguments") or {},
        )
        payload = {
            "status": "success" if record.get("ok") else "error",
            "stdout": str(record.get("result_excerpt") or "")[:8000],
            "exit_code": record.get("exit_code"),
            "error": record.get("error"),
            "duration_ms": record.get("ms"),
        }
        self._emit(
            "tool_result",
            call_id=call_id,
            tool_name=str(record.get("tool") or "unknown"),
            content=json.dumps(payload, ensure_ascii=False),
        )
