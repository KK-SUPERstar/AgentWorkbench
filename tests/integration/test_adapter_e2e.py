"""P1 #2: Adapter 端到端集成测试。

真实本地 SSE 服务器（tests/_harness_e2e.MockLLMServer）+ 真实 AppService +
真实 RuntimeManager + 真实 PydanticAIAdapter + 真实 SQLite。测试层无任何
HTTP mock：唯一假件是本地服务器本身（与 test_harness_interrupt 同口径）。

证明 adapter 的真实路径：
- 流式：SSE 增量 -> assistant_delta 事件 -> turn completed + usage 落库。
- 结构化错误：401 -> turn failed + turn_error 事件。

teardown 必须 server.stop() + await service.shutdown()，否则 runtime 挂起
任务会卡死 pytest 事件循环排水（与既有 e2e 测试同口径）。
"""
from __future__ import annotations

import pytest

from tests._harness_e2e import MockLLMServer, build_service, events_of, wait_terminal


@pytest.mark.asyncio
async def test_adapter_streams_text_deltas_and_completes(tmp_path, monkeypatch):
    server = MockLLMServer("ok")
    service, model, session, events = build_service(
        tmp_path, monkeypatch, base_url=server.base_url, workspace=tmp_path,
    )
    try:
        service.send_message(session.id, "hello")
        turn = await wait_terminal(service, session.id)
        assert turn.status == "completed"

        deltas = events_of(events, "assistant_delta")
        assert deltas, "流式增量事件必须真实到达"
        joined = "".join(str(d.get("text") or "") for d in deltas)
        assert "Hello" in joined and "world" in joined

        assistant = [m for m in service.messages(session.id) if m.role == "assistant"]
        assert assistant and assistant[-1].content == joined
        assert server.request_count >= 1, "本地服务器必须收到真实 HTTP 请求"

        # 终态事件由 finalizer 异步分发：轮询等待而不是固定 sleep(0.3)，
        # 避免全量并发跑时被调度抖动误判为失败（shutdown 会取消在途轮次
        # 并补发 cancelled，所以必须在 shutdown 前断言 completed）。
        import asyncio as _asyncio

        finished: list[dict] = []
        for _ in range(100):  # 最多等 5s，正常在毫秒级到达
            finished = events_of(events, "turn_finished")
            if finished:
                break
            await _asyncio.sleep(0.05)
        assert finished, "turn_finished 事件必须真实到达"
        assert finished[-1].get("status") == "completed"
        stored = service.repo.turns.get(turn.id)
        assert stored is not None and stored.usage, "usage 必须随终态写入 Turn 记录"
    finally:
        server.stop()
        await service.shutdown()


@pytest.mark.asyncio
async def test_adapter_reports_structured_failure_on_401(tmp_path, monkeypatch):
    server = MockLLMServer("auth_401")
    service, model, session, events = build_service(
        tmp_path, monkeypatch, base_url=server.base_url,
    )
    try:
        service.send_message(session.id, "hello")
        turn = await wait_terminal(service, session.id)
        assert turn.status == "failed"
    finally:
        server.stop()
        await service.shutdown()

    errors = events_of(events, "turn_error")
    assert errors, "401 必须产生结构化 turn_error 事件"
    payload = errors[-1].get("payload") or {}
    assert payload.get("category") or payload.get("code")
