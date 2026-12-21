"""Shared end-to-end harness for H1 interrupt / retry integration tests.

Real local OpenAI-compatible HTTP server (threaded ``http.server``, plain SSE
``data: {...}\\n\\n``), real ``AppService`` + real ``RuntimeManager`` + real
SQLite + real ``PydanticAIAdapter``. No model/HTTP mock lives in the test
layer; the only fake is the local server itself.
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from agent_workbench.application.service import AppService
from agent_workbench.domain.entities import ModelConfig

TERMINAL_STATUSES = {"completed", "interrupted", "failed", "cancelled"}


def _chunk(
    *,
    content: str | None = None,
    tool_call: dict[str, Any] | None = None,
    finish: str | None = None,
    usage: dict[str, Any] | None = None,
) -> bytes:
    delta: dict[str, Any] = {}
    if content is not None:
        delta["content"] = content
    if tool_call is not None:
        delta["tool_calls"] = [tool_call]
    choice: dict[str, Any] = {"index": 0, "delta": delta, "finish_reason": finish}
    chunk: dict[str, Any] = {
        "id": "chatcmpl-e2e",
        "object": "chat.completion.chunk",
        "created": 1_700_000_000,
        "model": "local-model",
        "choices": [choice],
    }
    if usage is not None:
        chunk["usage"] = usage
    return f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode("utf-8")


def _tool_call(index: int, call_id: str, name: str, arguments: str) -> dict[str, Any]:
    return {
        "index": index,
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


class _Handler(BaseHTTPRequestHandler):
    server: "MockLLMServer"  # type: ignore[assignment]

    def log_message(self, *args: Any) -> None:  # noqa: D401
        return

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        self.server.llm.note_request(body)
        self.server.llm.handle(self)

    do_GET = do_POST  # type: ignore[assignment]


class MockLLMServer:
    """Threaded local OpenAI-compatible endpoint driven by a scenario tag."""

    def __init__(self, scenario: str) -> None:
        self.scenario = scenario
        self.requests: list[dict[str, Any]] = []
        self.lock = threading.Lock()
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._httpd.llm = self  # type: ignore[attr-defined]
        self.thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def port(self) -> int:
        return self._httpd.server_address[1]

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    @property
    def request_count(self) -> int:
        with self.lock:
            return len(self.requests)

    def note_request(self, body: bytes) -> None:
        try:
            parsed: dict[str, Any] = json.loads(body.decode("utf-8") or "{}")
        except Exception:
            parsed = {"raw": body.decode("utf-8", "replace")}
        with self.lock:
            self.requests.append(parsed)

    # -- scenario routing -------------------------------------------------

    def handle(self, handler: BaseHTTPRequestHandler) -> None:
        handler.close_connection = True
        if self.scenario == "auth_401":
            self._json(handler, 401, {"error": {"message": "invalid api key"}},
                       {"x-request-id": "req-401-e2e"})
        elif self.scenario == "rate_limit":
            self._json(handler, 429, {"error": {"type": "rate_limit_exceeded", "message": "slow down"}},
                       {"Retry-After": "0"})
        elif self.scenario == "flip_500":
            if self.request_count < 3:
                self._json(handler, 500, {"error": {"message": "boom 500"}},
                           {"x-request-id": f"req-500-{self.request_count}"})
            else:
                self._sse_ok(handler)
        elif self.scenario == "partial_stream":
            self._sse_partial(handler)
        elif self.scenario == "chunked_half":
            self._sse_chunked_half(handler)
        elif self.scenario == "tool_then_close":
            self._sse_tool_then_close(handler)
        elif self.scenario == "repeat_tool":
            self._sse_repeat_tool(handler)
        elif self.scenario == "report_intent_need_info":
            self._sse_report_intent_need_info(handler)
        else:
            self._sse_ok(handler)

    # -- response builders -------------------------------------------------

    def _json(
        self,
        handler: BaseHTTPRequestHandler,
        status: int,
        obj: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(body)))
        for name, value in (headers or {}).items():
            handler.send_header(name, value)
        handler.end_headers()
        handler.wfile.write(body)
        handler.wfile.flush()

    def _sse_start(self, handler: BaseHTTPRequestHandler) -> None:
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Cache-Control", "no-cache")
        handler.end_headers()

    def _sse_ok(self, handler: BaseHTTPRequestHandler) -> None:
        self._sse_start(handler)
        handler.wfile.write(_chunk(content="Hello "))
        handler.wfile.write(_chunk(content="world!"))
        handler.wfile.write(_chunk(
            finish="stop",
            usage={"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
        ))
        handler.wfile.write(b"data: [DONE]\n\n")
        handler.wfile.flush()

    @staticmethod
    def _chunked_write(handler: BaseHTTPRequestHandler, payloads: list[bytes], cut: bytes) -> None:
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Transfer-Encoding", "chunked")
        handler.end_headers()
        for payload in payloads:
            handler.wfile.write(f"{len(payload):X}\r\n".encode("ascii") + payload + b"\r\n")
        handler.wfile.write(cut)
        handler.wfile.flush()
        try:
            handler.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def _sse_partial(self, handler: BaseHTTPRequestHandler) -> None:
        # Two deltas flush, then the third chunk is cut mid-frame: incomplete
        # chunked read with partial text already persisted.
        self._chunked_write(
            handler,
            [_chunk(content="Hello "), _chunk(content="partial")],
            b"3\r\nHel",
        )

    def _sse_chunked_half(self, handler: BaseHTTPRequestHandler) -> None:
        # One chunk flushes, the second arrives only half-framed.
        self._chunked_write(handler, [_chunk(content="truncated ")], b"5\r\nHel")

    def _sse_tool_then_close(self, handler: BaseHTTPRequestHandler) -> None:
        self._sse_start(handler)
        handler.wfile.write(_chunk(tool_call=_tool_call(0, "call-e2e-1", "git_status", "")))
        handler.wfile.write(_chunk(tool_call=_tool_call(0, "call-e2e-1", "git_status", "{}")))
        handler.wfile.flush()
        try:
            handler.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def _sse_repeat_tool(self, handler: BaseHTTPRequestHandler) -> None:
        # Repeatedly ask for the same read-only tool; after the loop would
        # naturally stop, return a final text answer so the turn terminates.
        self._sse_start(handler)
        if self.request_count <= 3:
            handler.wfile.write(_chunk(tool_call=_tool_call(0, "call-e2e-1", "git_status", "{}")))
            handler.wfile.write(_chunk(finish="tool_calls"))
        else:
            handler.wfile.write(_chunk(content="done"))
            handler.wfile.write(_chunk(finish="stop"))
        handler.wfile.write(b"data: [DONE]\n\n")
        handler.wfile.flush()

    def _sse_report_intent_need_info(self, handler: BaseHTTPRequestHandler) -> None:
        # 首次请求调用 report_intent(need_info)（触发群组暂停），
        # 后续（同轮拿到工具结果后 / resume 后续跑的其他成员）返回普通文本。
        self._sse_start(handler)
        if self.request_count == 1:
            handler.wfile.write(_chunk(tool_call=_tool_call(
                0, "call-intent-1", "report_intent",
                json.dumps({"status": "need_info", "reason": "请补充验收口径"}, ensure_ascii=False),
            )))
            handler.wfile.write(_chunk(finish="tool_calls"))
        else:
            handler.wfile.write(_chunk(content="已收到，按当前信息继续推进。"))
            handler.wfile.write(_chunk(finish="stop"))
        handler.wfile.write(b"data: [DONE]\n\n")
        handler.wfile.flush()

    def stop(self) -> None:
        try:
            self._httpd.shutdown()
            self._httpd.server_close()
            self.thread.join(timeout=2)
        except Exception:
            pass


def build_service(
    tmp_path: Any,
    monkeypatch: Any,
    *,
    base_url: str,
    params: dict[str, Any] | None = None,
    workspace: Any = None,
    permissions: dict[str, bool] | None = None,
):
    """Real AppService + SQLite wired to the local mock endpoint."""
    monkeypatch.setenv("AGENT_WORKBENCH_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    service = AppService.create()
    model = service.save_model(
        ModelConfig(
            "", "E2E", "openai", base_url, "local-model",
            params=dict(params or {}),
        ),
        api_key="e2e-key",
    )
    session = service.create_session(
        name="e2e",
        model_config_id=model.id,
        workspace_path=str(workspace) if workspace else None,
        permissions=permissions,
    )
    events: list[Any] = []
    service.event_bus.subscribe(lambda ev: events.append(ev))
    return service, model, session, events


async def wait_terminal(service: AppService, session_id: str, *, timeout: float = 15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        turns = service.repo.turns.list_by_session(session_id)
        if turns and turns[-1].status in TERMINAL_STATUSES:
            return turns[-1]
        await asyncio.sleep(0.05)
    raise TimeoutError(f"turn for {session_id} did not reach a terminal status")


def events_of(events: list[Any], kind: str) -> list[dict[str, Any]]:
    return [ev.data for ev in events if ev.kind == kind]
