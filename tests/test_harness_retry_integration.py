"""H1 module C — retry / classification / usage integration over a real local
OpenAI-compatible HTTP endpoint.

Every test drives the real ``AppService`` + real ``RuntimeManager`` + real
SQLite + real ``PydanticAIAdapter`` against a threaded local SSE server; the
only fake is the server itself.
"""

from __future__ import annotations

import pytest

from tests._harness_e2e import MockLLMServer, build_service, events_of, wait_terminal

FAST_RETRY = {
    "retry": {
        "attempts": 2,
        "base_delay_s": 0.01,
        "max_delay_s": 0.01,
        "jitter_ratio": 0.0,
        "respect_retry_after": True,
    }
}


@pytest.mark.asyncio
async def test_connect_refused_failed_no_partial(tmp_path, monkeypatch):
    server = MockLLMServer("ok")
    closed_url = server.base_url
    server.stop()

    service, _model, session, events = build_service(
        tmp_path, monkeypatch, base_url=closed_url, params=FAST_RETRY,
    )
    try:
        service.send_message(session.id, "hello")
        turn = await wait_terminal(service, session.id)

        # G4/L1 新契约：连接失败（可恢复、无副作用）→ SDK 无法安全单请求重试
        # （conversation 复用会重复注入原话），映射为可恢复 INTERRUPTED，
        # 不自动重试、不重复注入用户原话。
        assert turn.status == "interrupted"
        assert server.request_count == 0
        retries = events_of(events, "adapter_retry")
        assert retries == []
        errors = service.list_turn_errors(session.id)
        assert len(errors) == 1
        err = errors[0]
        assert err["category"] == "Connection"
        assert err["retryable"] is True

        assistant = [m for m in service.messages(session.id) if m.role == "assistant"]
        assert assistant == []
        latest = service.latest_turn_error(session.id)
        assert latest is not None and latest["turn_id"] == turn.id
    finally:
        await service.shutdown()


@pytest.mark.asyncio
async def test_rate_limit_interrupted_no_retry(tmp_path, monkeypatch):
    server = MockLLMServer("rate_limit")
    service, _model, session, events = build_service(
        tmp_path, monkeypatch, base_url=server.base_url, params=FAST_RETRY,
    )
    try:
        service.send_message(session.id, "hello")
        turn = await wait_terminal(service, session.id)

        # G4/L1：429 可恢复 → interrupted（人工续跑），不自动重试
        #（SDK 单请求重试会重复注入用户 prompt）。
        assert turn.status == "interrupted"
        assert server.request_count == 1
        retries = events_of(events, "adapter_retry")
        assert retries == []
        err = service.latest_turn_error(session.id)
        assert err is not None
        assert err["category"] in {"RateLimit", "BurstProtection"}
        assert err["retryable"] is True
    finally:
        server.stop()
        await service.shutdown()


@pytest.mark.asyncio
async def test_500_interrupted_no_retry(tmp_path, monkeypatch):
    server = MockLLMServer("flip_500")
    params = {"retry": {"attempts": 3, "base_delay_s": 0.01, "max_delay_s": 0.01,
                         "jitter_ratio": 0.0}}
    service, _model, session, events = build_service(
        tmp_path, monkeypatch, base_url=server.base_url, params=params,
    )
    try:
        service.send_message(session.id, "hello")
        turn = await wait_terminal(service, session.id)

        # G4/L1：服务端暂时性异常（500）可恢复 → interrupted（人工续跑），
        # 不自动重试（SDK 单请求重试会重复注入用户 prompt）。
        assert turn.status == "interrupted"
        assert server.request_count == 1
        retries = events_of(events, "adapter_retry")
        assert retries == []
    finally:
        server.stop()
        await service.shutdown()


@pytest.mark.asyncio
async def test_401_authentication_single_request_auth_expired(tmp_path, monkeypatch):
    server = MockLLMServer("auth_401")
    service, _model, session, events = build_service(
        tmp_path, monkeypatch, base_url=server.base_url, params=FAST_RETRY,
    )
    try:
        service.send_message(session.id, "hello")
        turn = await wait_terminal(service, session.id)

        assert turn.status == "failed"
        # 401 is non-retryable: exactly one request reaches the server.
        assert server.request_count == 1
        err = service.latest_turn_error(session.id)
        assert err is not None
        assert err["category"] == "Authentication"
        actions = [a.get("action") for a in err["payload"].get("recovery_actions", [])]
        assert "reauthenticate" in actions

        updated = service.get_session(session.id)
        assert updated.connection_state == "auth_expired"
        assert err["payload"].get("request_id") == "req-401-e2e"
    finally:
        server.stop()
        await service.shutdown()


@pytest.mark.asyncio
async def test_success_records_real_usage(tmp_path, monkeypatch):
    server = MockLLMServer("ok")
    service, _model, session, _events = build_service(
        tmp_path, monkeypatch, base_url=server.base_url, params=FAST_RETRY,
    )
    try:
        service.send_message(session.id, "hello")
        turn = await wait_terminal(service, session.id)
        assert turn.status == "completed"

        summary = service.harness_budget_summary("session", session.id)
        # SSE carries an explicit usage block, so token numbers must match it.
        assert summary["requests"] >= 1
        assert summary["input_tokens"] == 10
        assert summary["output_tokens"] == 4

        provider_summary = service.harness_budget_summary("provider", "openai")
        assert provider_summary["requests"] >= 1
        assert provider_summary["input_tokens"] == 10
        model_summary = service.harness_budget_summary("model", "openai:local-model")
        assert model_summary["requests"] >= 1
        assert model_summary["output_tokens"] == 4
    finally:
        server.stop()
        await service.shutdown()
