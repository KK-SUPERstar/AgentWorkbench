"""Group member deep-thinking: capability gate, injection, downgrade audit, usage."""
from __future__ import annotations

import dataclasses
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from agent_workbench.api.routers import models as models_router
from agent_workbench.api.schemas import GroupMemberIntentsPayload
from agent_workbench.application.service import AppService
from agent_workbench.adapters.pydantic_ai import PydanticAIAdapter
from agent_workbench.domain.entities import ModelConfig, Session
from agent_workbench.providers.factory import model_settings
from agent_workbench.providers.specs import model_supports_thinking, resolve_member_thinking
from agent_workbench.runtime.agent_builder import build_agent
from agent_workbench.runtime.context_engine import record_group_intent_audit
from agent_workbench.runtime.conversation import ConversationManager
from agent_workbench.runtime.events import EventBus
from agent_workbench.runtime.execution_pipeline import ExecutionPipeline
from agent_workbench.runtime.intent import (
    audit_injection,
    intent_ref as intent_hash,
    is_structured_intent,
    normalize_intent,
)
from agent_workbench.runtime.manager import RuntimeManager
from agent_workbench.runtime.memory import MemoryService
from agent_workbench.security.credentials import CredentialStore
from agent_workbench.storage.database import Database
from agent_workbench.storage.migrations import apply_migrations
from agent_workbench.storage.repositories import Repository
from agent_workbench.tools.context import SessionDeps


def _repo(tmp: Path) -> Repository:
    db = Database(tmp / "app.db")
    apply_migrations(db)
    return Repository(db)


def _model(repo: Repository, model_id: str, capabilities: dict) -> ModelConfig:
    model = ModelConfig(
        id=model_id,
        display_name="Model " + model_id,
        provider="openai_compatible",
        model_id="deepseek-reasoner",
        base_url="https://api.example.com",
        credential_ref="cred_1",
        params={"temperature": 0.3},
        capabilities=capabilities,
    )
    return repo.models.create(model)


def _session(repo: Repository, sid: str, model_id: str | None) -> Session:
    model = repo.models.get(model_id) if model_id else None
    session = Session(
        id=sid,
        name=sid,
        workspace_path=str(Path(tempfile.gettempdir()) / "ws"),
        model_config_id=model.id if model else "",
        model_snapshot=model.snapshot() if model else {},
        adapter_type="pydantic_ai",
        permissions={},
    )
    return repo.sessions.create(session)


def _manager(repo: Repository, tmp: Path) -> RuntimeManager:
    bus = EventBus()
    bus.set_journal(repo.events)
    return RuntimeManager(
        repo=repo,
        credentials=CredentialStore(repo.secrets),
        event_bus=bus,
        conversations=ConversationManager(tmp / "conversations.db"),
        memory=MemoryService(tmp / "memory.db", project_id="test"),
    )


def _service(repo: Repository, tmp: Path) -> AppService:
    bus = EventBus()
    bus.set_journal(repo.events)
    credentials = CredentialStore(repo.secrets)
    conversations = ConversationManager(tmp / "svc-conversations.db")
    memory = MemoryService(tmp / "svc-memory.db", project_id="test")
    runtime = RuntimeManager(
        repo=repo,
        credentials=credentials,
        event_bus=bus,
        conversations=conversations,
        memory=memory,
    )
    return AppService(
        repo=repo,
        credentials=credentials,
        conversations=conversations,
        event_bus=bus,
        runtime=runtime,
        memory=memory,
    )


# ----------------------------- capability helpers ---------------------------


def test_capability_is_tri_valued() -> None:
    assert model_supports_thinking(None) is None
    assert model_supports_thinking(ModelConfig(
        id="a", display_name="a", provider="openai_compatible", model_id="m",
        base_url="https://x", capabilities={},
    )) is False
    assert model_supports_thinking(ModelConfig(
        id="a", display_name="a", provider="openai_compatible", model_id="m",
        base_url="https://x", capabilities={"supports_thinking": False},
    )) is False
    assert model_supports_thinking(ModelConfig(
        id="a", display_name="a", provider="openai_compatible", model_id="m",
        base_url="https://x", capabilities={"supports_thinking": True},
    )) is True
    # Route placeholder providers are never treated as thinking-capable.
    assert model_supports_thinking(ModelConfig(
        id="a", display_name="a", provider="codex", model_id="m",
        base_url="https://x", capabilities={"supports_thinking": True},
    )) is False


def test_resolve_member_thinking() -> None:
    unsupported = ModelConfig(
        id="a", display_name="a", provider="openai_compatible", model_id="m",
        base_url="https://x", capabilities={},
    )
    supported = ModelConfig(
        id="b", display_name="b", provider="openai_compatible", model_id="m",
        base_url="https://x", capabilities={"supports_thinking": True},
    )
    assert resolve_member_thinking("high", unsupported) == ("off", "model_unsupported")
    assert resolve_member_thinking("high", supported) == ("high", None)
    assert resolve_member_thinking("off", supported) == ("off", None)
    assert resolve_member_thinking("off", None) == ("off", None)
    assert resolve_member_thinking("high", None) == ("off", "model_unsupported")


def test_model_settings_overrides_params_thinking() -> None:
    cfg = ModelConfig(
        id="a", display_name="a", provider="openai_compatible", model_id="m",
        base_url="https://x", params={"temperature": 0.3, "thinking": True},
    )
    assert model_settings(cfg)["thinking"] is True
    assert model_settings(cfg, thinking="high")["thinking"] == "high"
    assert model_settings(cfg, thinking="off")["thinking"] is False


# ------------------------------- intent layer -------------------------------


def test_intent_thinking_defaults_off_and_hash_is_stable() -> None:
    base = {"goal": "完成实现", "done_criteria": "测试通过"}
    legacy_before = intent_hash(normalize_intent(base))
    assert normalize_intent(base) == base
    assert normalize_intent({**base, "thinking": "off"}) == base
    assert intent_hash(normalize_intent({**base, "thinking": "off"})) == legacy_before
    high = normalize_intent({**base, "thinking": "high"})
    assert high["thinking"] == "high"
    assert intent_hash(high) != legacy_before
    assert is_structured_intent({"thinking": "high"}) is True
    assert is_structured_intent({"goal": "g", "done_criteria": "d"}) is True
    assert is_structured_intent({"thinking": "off"}) is False


def test_usage_dict_reports_reasoning_tokens_inside_output() -> None:
    adapter = object.__new__(PydanticAIAdapter)
    adapter.usage = SimpleNamespace(
        input_tokens=10,
        output_tokens=20,
        output_reasoning_tokens=8,
        requests=1,
        tool_calls=0,
        cost=None,
        details={},
    )
    usage = adapter.usage_dict()
    assert usage["reasoning_tokens"] == 8
    assert usage["output_tokens"] == 20
    # Missing field degrades to zero rather than failing usage accounting.
    adapter.usage = SimpleNamespace(
        input_tokens=1, output_tokens=2, requests=1, tool_calls=0, cost=None, details={},
    )
    assert adapter.usage_dict()["reasoning_tokens"] == 0


def test_intent_audit_carries_thinking_fields(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    base = {"goal": "完成实现", "done_criteria": "测试通过", "thinking": "high"}
    raw = normalize_intent(base)
    audit = audit_injection(
        raw_intent=raw, group_objective=None, handoff="message", round_no=0,
        effective_thinking="off", downgraded_reason="model_unsupported",
    )
    assert audit["thinking"] == "high"
    assert audit["effective_thinking"] == "off"
    assert audit["downgraded_reason"] == "model_unsupported"
    plain = audit_injection(raw_intent=base, group_objective=None, handoff="message", round_no=0)
    assert plain["thinking"] == "high"
    assert plain["effective_thinking"] == "high"
    assert plain["downgraded_reason"] is None
    record_group_intent_audit(
        repo,
        turn_id="t",
        session_id="s_a",
        audit=audit,
    )
    rows = repo.db.query("SELECT intent_audit_json FROM context_manifests WHERE turn_id='t'")
    assert rows and json.loads(rows[0]["intent_audit_json"])["thinking"] == "high"


def test_schema_rejects_unknown_thinking() -> None:
    with pytest.raises(ValidationError):
        GroupMemberIntentsPayload.model_validate({
            "intents": {"s1": {"goal": "g", "done_criteria": "d", "thinking": "medium"}},
        })


# --------------------- model update preserves old config --------------------


def test_update_model_keeps_unsubmitted_fields_and_clears_explicit_empty(tmp_path: Path, monkeypatch) -> None:
    repo = _repo(tmp_path)
    service = _service(repo, tmp_path)
    model = ModelConfig(
        id="m1",
        display_name="M1",
        provider="openai_compatible",
        model_id="deepseek-reasoner",
        base_url="https://api.example.com",
        credential_ref="cred_existing",
        params={"temperature": 0.2},
        capabilities={"supports_thinking": True},
    )
    repo.models.create(model)

    app = FastAPI()
    monkeypatch.setattr(models_router, "get_service", lambda: service)
    app.state.rt = SimpleNamespace(
        service=service,
        log=SimpleNamespace(write=lambda *args, **kwargs: None),
    )
    app.include_router(models_router.router)
    client = TestClient(app)

    base_payload = {
        "display_name": "M1",
        "provider": "openai_compatible",
        "base_url": "https://api.example.com",
        "model_id": "deepseek-reasoner",
    }
    # Omit params/capabilities/api_key: all must be preserved.
    resp = client.put("/models/m1", json={**base_payload, "display_name": "M1 renamed"})
    assert resp.status_code == 200, resp.text
    saved = repo.models.get("m1")
    assert saved.display_name == "M1 renamed"
    assert saved.params == {"temperature": 0.2}
    assert saved.capabilities == {"supports_thinking": True}
    assert saved.credential_ref == "cred_existing"

    # Explicit null also means preserve.
    resp = client.put("/models/m1", json={**base_payload, "params": None, "capabilities": None})
    assert resp.status_code == 200, resp.text
    saved = repo.models.get("m1")
    assert saved.params == {"temperature": 0.2}
    assert saved.capabilities == {"supports_thinking": True}

    # Explicit {} clears, and new params still save.
    resp = client.put(
        "/models/m1",
        json={**base_payload, "params": {"temperature": 0.9}, "capabilities": {}},
    )
    assert resp.status_code == 200, resp.text
    saved = repo.models.get("m1")
    assert saved.params == {"temperature": 0.9}
    assert saved.capabilities == {}
    assert saved.credential_ref == "cred_existing"


def _model_cfg(model_id: str = "", display_name: str = "M-cred") -> ModelConfig:
    return ModelConfig(
        id=model_id,
        display_name=display_name,
        provider="openai_compatible",
        model_id="deepseek-reasoner",
        base_url="https://api.example.com",
    )


def test_save_model_reuses_existing_credential_slot(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    service = _service(repo, tmp_path)
    model = service.save_model(_model_cfg(), api_key="sk-secret")
    assert model.credential_ref
    updated = service.save_model(
        _model_cfg(model_id=model.id, display_name="M-cred-2"),
        api_key="sk-secret-2",
    )
    assert updated.credential_ref == model.credential_ref
    assert service.credentials.load(model.credential_ref) == "sk-secret-2"


# ------------------------- group save validation & read ---------------------


@pytest.mark.asyncio
async def test_set_member_intents_checks_only_when_model_declared_unsupported(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    manager = _manager(repo, tmp_path)
    supported = _model(repo, "m_ok", {"supports_thinking": True})
    unsupported = _model(repo, "m_no", {})
    _session(repo, "s_supported", supported.id)
    _session(repo, "s_unsupported", unsupported.id)
    _session(repo, "s_user", supported.id)

    group = await manager.create_group(
        name="g", objective="o", workspace_path=str(tmp_path / "ws"),
        member_session_ids=["s_user", "s_supported", "s_unsupported"],
        roles={"s_user": "user"}, handoff="message",
    )
    # Member whose session is missing (unbound) — capability is unknown (None).
    repo.groups.add_member(group.id, "s_ghost", "speaker", 3)

    ok_intent = {"goal": "g", "done_criteria": "d", "thinking": "high"}
    with pytest.raises(ValueError, match="不支持深度思考"):
        manager.set_member_intents(group.id, {"s_unsupported": ok_intent})

    # Member without a session can save high; runtime will degrade later.
    # Supported model accepts high too.
    manager.set_member_intents(group.id, {
        "s_ghost": ok_intent,
        "s_supported": ok_intent,
    })

    detail = manager.group_detail(group.id)
    by_sid = {m["session_id"]: m for m in detail["members"]}
    assert by_sid["s_supported"]["member_intent"]["thinking"] == "high"
    assert by_sid["s_supported"]["model_supports_thinking"] is True
    assert by_sid["s_unsupported"]["model_supports_thinking"] is False
    assert not by_sid["s_unsupported"]["member_intent"]
    assert by_sid["s_ghost"]["model_supports_thinking"] is None
    assert isinstance(by_sid["s_ghost"]["member_intent"], dict), by_sid
    assert by_sid["s_ghost"]["member_intent"]["thinking"] == "high"
    assert by_sid["s_ghost"]["model_config_id"] is None


# ---------------------------- runtime end-to-end ----------------------------


class _Host:
    def __init__(self, repo, manager, session_id, events):
        self.repo = repo
        self.manager = manager
        self.session_id = session_id
        self.event_bus = events
        self.bus = SimpleNamespace(mark_completed=lambda *_: None, requeue=lambda *a, **k: None)
        self.memory = None
        self.conversations = SimpleNamespace(
            load=self._load, save=self._save,
        )
        self.semaphore = None
        self.memory_context_provider = None
        self.memory_authorized_provider = None
        self.memory_record_provider = None
        self.usage_record_provider = None
        self.guard_settings_provider = None
        self._partial_text = []
        self._guard = None
        self._guard_fatal = None
        self._side_effects = None
        self._turn_tool_names = []
        self._turn_tool_calls = 0
        self._tool_started = {}
        self._tool_fingerprints = {}
        self._tool_args = {}
        self._tool_effects = {}
        self.on_read_advice = None
        self.read_side_effect_state = None
        self.unexpected_error_hint = None

    async def _load(self, *args, **kwargs):
        return {"messages": []}

    async def _save(self, *args, **kwargs):
        return None

    def _append_note(self, *args, **kwargs):
        pass

    def _on_tool_call(self, *args, **kwargs):
        pass

    def _on_tool_result(self, *args, **kwargs):
        pass

    def _on_codex_approval(self, *args, **kwargs):
        pass


class _Lifecycle:
    def __init__(self):
        self.finished = []

    def finish_completed(self, turn, usage, output_message_id=None):
        self.finished.append(("completed", turn.id, usage))

    def finish_failed(self, *args, **kwargs):
        self.finished.append(("failed", args))

    def set_connection(self, state):
        pass

    def set_status(self, status):
        pass


@pytest.mark.asyncio
async def test_runtime_downgrade_audits_three_fields_and_dedupes(tmp_path: Path, monkeypatch) -> None:
    from agent_workbench.runtime import execution_pipeline as pipeline_module

    repo = _repo(tmp_path)
    model = _model(repo, "m_runtime", {"supports_thinking": True})
    _session(repo, "s_a", model.id)
    _session(repo, "s_user", model.id)
    manager = _manager(repo, tmp_path)
    manager.context_manager = None
    group = await manager.create_group(
        name="g", objective="o", workspace_path=str(tmp_path / "ws"),
        member_session_ids=["s_user", "s_a"],
        roles={"s_user": "user"}, handoff="message",
    )
    manager.set_member_intents(group.id, {
        "s_a": {"goal": "完成实现", "done_criteria": "测试通过", "thinking": "high"},
    })
    group = repo.groups.get(group.id)

    # Model flips to unsupported *after* the intent had been saved.
    model.capabilities = {}
    repo.models.update(model)

    events = manager.event_bus
    emitted = []

    def _listener(event):
        if event.kind == "group":
            emitted.append(event)

    events.subscribe(_listener)

    captured = {}

    class FakeAdapter:
        def __init__(self):
            self.connection_state = "connected"
            self.result = None

        def set_event_handler(self, handler):
            pass

        async def send_message(self, text):
            pass

        async def wait_for_completion(self):
            pass

        async def get_output(self):
            return "done"

        def usage_dict(self):
            return {"input_tokens": 10, "output_tokens": 7, "reasoning_tokens": 5}

    def fake_create_adapter(*args, **kwargs):
        captured["deps"] = kwargs["deps"]
        return FakeAdapter()

    monkeypatch.setattr(pipeline_module, "create_adapter", fake_create_adapter)
    host = _Host(repo, manager, "s_a", events)
    pipeline = ExecutionPipeline(host, _Lifecycle())
    async def noop(*args, **kwargs):
        return None

    monkeypatch.setattr(pipeline, "notify_manager_completed", noop)

    for idx in (1, 2):
        turn_id = f"turn_r{idx}"
        repo.turns.create(turn_id=turn_id, session_id="s_a", trigger="user")
        turn = repo.turns.get(turn_id)
        request = SimpleNamespace(collaboration_id=group.collaboration_id, text="hello", delivery_id=None)
        session = repo.sessions.get("s_a")
        await pipeline.run_agent(session, model, "sk-test", turn, request)

    assert captured["deps"].member_thinking == "off"
    # Both turns audit configured/effective/reason, with downgraded ones recorded.
    rows = repo.db.query(
        "SELECT intent_audit_json FROM context_manifests "
        "WHERE context_session_id='s_a' AND adapter_id='group_intent_audit' ORDER BY rowid"
    )
    audits = [json.loads(r["intent_audit_json"]) for r in rows if r["intent_audit_json"]]
    assert len(audits) == 2, rows
    assert audits[0] == audits[1]
    assert audits[0]["thinking"] == "high"
    assert audits[0]["effective_thinking"] == "off"
    assert audits[0]["downgraded_reason"] == "model_unsupported"

    downgraded = [e for e in emitted if e.data.get("status") == "thinking_downgraded"]
    assert len(downgraded) == 1, emitted
    data = downgraded[0].data
    assert data["configured_thinking"] == "high"
    assert data["effective_thinking"] == "off"
    assert data["downgraded_reason"] == "model_unsupported"
    assert data["model_config_id"] == model.id


# ------------------------------ build_agent --------------------------------


def test_build_agent_passes_member_thinking_override(tmp_path: Path, monkeypatch) -> None:
    repo = _repo(tmp_path)
    model = _model(repo, "m_build", {"supports_thinking": True})
    session = _session(repo, "s_build", model.id)
    captured = {}

    class FakeAgent:
        def __init__(self, model_obj, **kwargs):
            captured["kwargs"] = kwargs

    import agent_workbench.runtime.agent_builder as ab
    monkeypatch.setattr(ab, "Agent", FakeAgent)

    deps = SessionDeps(
        session_id=session.id,
        session_name=session.name,
        workspace_root=tmp_path,
        permissions={},
        attachments_dir=tmp_path,
        member_thinking="high",
    )
    build_agent(
        session=session,
        model_config=model,
        api_key="sk-test",
        deps=deps,
    )

    assert captured["kwargs"]["model_settings"]["thinking"] == "high"


def test_supported_thinking_capability_reaches_pydantic_request() -> None:
    from pydantic_ai.models import ModelRequestParameters
    from pydantic_ai.settings import ModelSettings

    from agent_workbench.providers.factory import build_model

    def _cfg(capabilities: dict) -> ModelConfig:
        return ModelConfig(
            id="m_profile",
            display_name="m_profile",
            provider="custom",
            model_id="fake-think",
            base_url="https://api.example.com/v1",
            timeout_s=30,
            max_output=1024,
            capabilities=capabilities,
        )

    supported = build_model(_cfg({"supports_thinking": True}), "sk-test")
    _, params = supported.prepare_request(
        ModelSettings(thinking="high"), ModelRequestParameters()
    )
    assert params.thinking == "high"

    # Without the explicit capability opt-in Pydantic AI's unknown-model profile
    # keeps its default and strips unified thinking (AW's gate handles the user
    # facing downgrade before this point).
    unsupported = build_model(_cfg({}), "sk-test")
    _, params = unsupported.prepare_request(
        ModelSettings(thinking="high"), ModelRequestParameters()
    )
    assert params.thinking is None


def test_thinking_profile_is_partial_merge_and_openai_only() -> None:
    from agent_workbench.providers.factory import build_model

    def _cfg(provider: str, model_id: str, base_url: str, capabilities: dict) -> ModelConfig:
        return ModelConfig(
            id="m_merge",
            display_name="m_merge",
            provider=provider,
            model_id=model_id,
            base_url=base_url,
            timeout_s=30,
            max_output=1024,
            capabilities=capabilities,
        )

    # Partial dict profile is merged on top of Pydantic AI's provider profile:
    # known-model fields such as context_window must be preserved.
    baseline = build_model(
        _cfg("openai", "gpt-5.2", "https://api.openai.com/v1", {}), "sk-test"
    )
    marked = build_model(
        _cfg("openai", "gpt-5.2", "https://api.openai.com/v1", {"supports_thinking": True}),
        "sk-test",
    )
    assert baseline.profile.get("context_window") == 400000
    assert marked.profile.get("context_window") == baseline.profile.get("context_window")
    assert marked.profile.get("openai_supports_reasoning") == baseline.profile.get(
        "openai_supports_reasoning"
    )
    assert marked.profile.get("supports_thinking") is True

    # Anthropic branch never receives OpenAI profile keys; its default profile
    # already supports unified thinking via its own adapter semantics.
    anthropic = build_model(
        _cfg("anthropic", "claude-opus-5-5", "https://api.anthropic.com", {"supports_thinking": True}),
        "sk-test",
    )
    assert anthropic.__class__.__name__ == "AnthropicModel"
    assert anthropic.profile.get("supports_thinking") is True
    assert not [key for key in anthropic.profile if str(key).startswith("openai_")]


def test_anthropic_unknown_model_name_still_keeps_thinking() -> None:
    from pydantic_ai.models import ModelRequestParameters
    from pydantic_ai.settings import ModelSettings

    from agent_workbench.providers.factory import build_model

    cfg = ModelConfig(
        id="m_anth_future",
        display_name="m_anth_future",
        provider="anthropic",
        model_id="claude-future-99",
        base_url="https://api.anthropic.com",
        timeout_s=30,
        max_output=1024,
        capabilities={"supports_thinking": True},
    )
    model = build_model(cfg, "sk-ant-test")
    assert model.__class__.__name__ == "AnthropicModel"
    # Pydantic AI 2.77's anthropic_model_profile sets supports_thinking=True
    # unconditionally, so unknown/new Claude model names are not stripped here.
    assert model.profile.get("supports_thinking") is True
    _, params = model.prepare_request(
        ModelSettings(thinking="high"), ModelRequestParameters()
    )
    assert params.thinking == "high"
