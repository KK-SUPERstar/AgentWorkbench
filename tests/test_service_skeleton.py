"""R2.1 — service skeletons, dependency direction and shadow delegation.

These tests lock the *shape* of the split, not its size: seven services exist,
they are reachable from ``AppService``, they never import the API layer or the
facade back, and the methods that already moved still behave exactly as before.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_workbench.application.service import AppService
from agent_workbench.application.services import (
    CollaborationService,
    HarnessService,
    MemoryDomainService,
    ModelService,
    PermissionService,
    Services,
    SessionService,
    SupervisionService,
    TaskService,
    build_services,
)
from agent_workbench.domain.entities import ModelConfig, Session
from agent_workbench.runtime.events import EventBus
from agent_workbench.storage.database import Database
from agent_workbench.storage.migrations import apply_migrations
from agent_workbench.storage.repositories import Repository

SERVICES_DIR = Path(__file__).resolve().parents[1] / "src" / "agent_workbench" / "application" / "services"


@pytest.fixture()
def repo(tmp_path):
    db = Database(tmp_path / "services.db")
    apply_migrations(db)
    return Repository(db)


def _runtime_stub():
    return SimpleNamespace(
        index_builder=SimpleNamespace(state_for=lambda workspace: {"phase": "idle", "workspace": workspace}),
    )


def test_build_services_returns_seven_domains(repo):
    services = build_services(repo=repo, runtime=_runtime_stub(), event_bus=EventBus())

    assert isinstance(services, Services)
    assert isinstance(services.session, SessionService)
    assert isinstance(services.task, TaskService)
    assert isinstance(services.memory, MemoryDomainService)
    assert isinstance(services.collaboration, CollaborationService)
    assert isinstance(services.supervision, SupervisionService)
    assert isinstance(services.model, ModelService)
    assert isinstance(services.harness, HarnessService)
    assert isinstance(services.permissions, PermissionService)
    assert set(services.as_dict()) == {
        "session", "task", "memory", "collaboration", "supervision", "model", "harness",
        "permissions",
    }


def test_services_share_repo_and_do_not_own_state(repo):
    services = build_services(repo=repo, runtime=_runtime_stub(), event_bus=EventBus())
    assert all(service.repo is repo for service in services.as_dict().values())
    # 服务不各自持有数据库连接或额外状态
    assert all(not hasattr(service, "db") for service in services.as_dict().values())


def _service_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
        elif isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
    return modules


def test_services_never_import_api_or_facade():
    for path in SERVICES_DIR.glob("*.py"):
        modules = _service_imports(path)
        bad = {
            name for name in modules
            if name.startswith("agent_workbench.api")
            or name == "agent_workbench.application.service"
        }
        assert not bad, f"{path.name} 引入了禁止的层：{bad}"


def test_service_package_has_no_sql():
    """R2.1 不允许把 SQL 搬进服务层；指纹必须保持 42/22。"""
    for path in SERVICES_DIR.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        for marker in ("SELECT ", "INSERT ", "UPDATE ", "DELETE FROM"):
            assert marker not in text, f"{path.name} 出现 SQL 字面量：{marker}"


def test_facade_delegates_harness_reads(repo):
    model = ModelConfig(
        id="m1", display_name="Test", provider="deepseek",
        base_url="https://api.deepseek.com", model_id="deepseek-v4-pro",
    )
    repo.models.create(model)
    session = repo.sessions.create(
        Session(id="s1", name="S1", model_config_id=model.id, model_snapshot=model.snapshot())
    )
    service = AppService(
        repo=repo,
        credentials=SimpleNamespace(),
        conversations=SimpleNamespace(),
        event_bus=EventBus(),
        runtime=SimpleNamespace(index_builder=SimpleNamespace(state_for=lambda ws: {"phase": "idle"})),
        memory=SimpleNamespace(),
    )

    calls: list[str] = []
    harness = service.services.harness
    harness.harness_tool_capabilities = lambda: calls.append("tools") or {"items": []}
    harness.harness_index_status = lambda sid: calls.append(f"index:{sid}") or {"available": False}
    harness.latest_turn_error = lambda sid: calls.append(f"error:{sid}") or None

    assert service.harness_tool_capabilities() == {"items": []}
    assert service.harness_index_status(session.id) == {"available": False}
    assert service.latest_turn_error(session.id) is None
    assert calls == ["tools", f"index:{session.id}", f"error:{session.id}"]


def test_moved_method_signatures_are_frozen():
    assert list(inspect.signature(AppService.harness_tool_capabilities).parameters) == ["self"]
    assert list(inspect.signature(AppService.harness_index_status).parameters) == ["self", "session_id"]
    assert list(inspect.signature(AppService.latest_turn_error).parameters) == ["self", "session_id"]


def test_harness_capabilities_semantics_unchanged(repo):
    harness = HarnessService(repo=repo, runtime=_runtime_stub(), event_bus=EventBus())
    payload = harness.harness_tool_capabilities()

    assert set(payload) == {"items", "sources", "counts"}
    counts = payload["counts"]
    assert counts["registered"] == len(payload["items"])
    assert counts["executable"] == sum(1 for tool in payload["items"] if tool["executable"])
    assert counts["local_executable"] == sum(
        1 for tool in payload["items"] if tool["executable"] and tool["source"] == "local"
    )
    assert counts["sources"] == len(payload["sources"])
    assert counts["unavailable_sources"] == sum(1 for source in payload["sources"] if not source["executable"])


def test_harness_index_status_requires_session(repo):
    harness = HarnessService(repo=repo, runtime=_runtime_stub(), event_bus=EventBus())
    with pytest.raises(KeyError):
        harness.harness_index_status("nope")


def test_harness_index_status_without_workspace(repo):
    model = ModelConfig(
        id="m1", display_name="Test", provider="deepseek",
        base_url="https://api.deepseek.com", model_id="deepseek-v4-pro",
    )
    repo.models.create(model)
    session = repo.sessions.create(
        Session(id="s1", name="S1", model_config_id=model.id, model_snapshot=model.snapshot())
    )
    harness = HarnessService(repo=repo, runtime=_runtime_stub(), event_bus=EventBus())

    payload = harness.harness_index_status(session.id)

    assert payload["available"] is False
    assert payload["reason"] == "workspace_not_set"
    assert payload["index"] is None and payload["build"] is None



# ---- R2.2 batch 1: Model domain ---------------------------------------------

def _facade(repo):
    return AppService(
        repo=repo,
        credentials=SimpleNamespace(),
        conversations=SimpleNamespace(),
        event_bus=EventBus(),
        runtime=_runtime_stub(),
        memory=SimpleNamespace(),
    )


def test_facade_delegates_model_writes_and_reads(repo):
    service = _facade(repo)
    calls: list[str] = []
    model = service.services.model
    model.list_models = lambda **kw: calls.append("list") or []
    model.list_api_models = lambda **kw: calls.append("api") or []
    model.get_model = lambda mid: calls.append(f"get:{mid}") or None
    model.save_model = lambda cfg, key=None: calls.append(f"save:{cfg.id}:{key}") or cfg
    model.delete_model = lambda mid: calls.append(f"delete:{mid}")
    model.ensure_codex_model = lambda: calls.append("codex") or None
    model.ensure_web_model = lambda: calls.append("web") or None

    assert service.list_models() == []
    assert service.list_api_models(enabled_only=False) == []
    assert service.get_model("m1") is None
    cfg = ModelConfig(id="m2", display_name="M2", provider="deepseek", base_url="", model_id="deepseek-v4-pro")
    assert service.save_model(cfg, "sk-1").id == "m2"
    service.delete_model("m2")
    service.ensure_codex_model()
    service.ensure_web_model()

    assert calls == [
        "list",
        "api",
        "get:m1",
        "save:m2:sk-1",
        "delete:m2",
        "codex",
        "web",
    ]


def test_facade_and_service_share_route_constants(repo):
    service = _facade(repo)

    assert service.services.model.CODEX_MODEL_ID == service.CODEX_MODEL_ID == "codex-app-server"
    assert service.services.model.WEB_MODEL_ID == service.WEB_MODEL_ID == "web-browser"
    assert service.ROUTE_PLACEHOLDER_PROVIDERS == {"codex", "web"}


def test_list_api_models_hides_route_placeholders(repo):
    repo.models.create(ModelConfig(
        id="api-1", display_name="API", provider="deepseek",
        base_url="https://api.deepseek.com", model_id="deepseek-v4-pro",
    ))
    repo.models.create(ModelConfig(
        id="native-1", display_name="Native", provider="codex",
        base_url="", model_id="codex", capabilities={"route": "native"},
    ))
    model = ModelService(repo=repo, credentials=SimpleNamespace())

    ids = [item.id for item in model.list_api_models()]

    assert ids == ["api-1"]
    assert {item.id for item in model.list_models()} == {"api-1", "native-1"}


def test_ensure_route_models_are_idempotent(repo):
    model = ModelService(repo=repo, credentials=SimpleNamespace())

    codex = model.ensure_codex_model()
    web = model.ensure_web_model()

    assert codex.id == "codex-app-server" and codex.timeout_s == 3600.0
    assert web.id == "web-browser" and web.timeout_s == 600.0
    assert model.ensure_codex_model() is not None
    assert len(model.list_models()) == 2
    # 占位行绝不能出现在 API 模型里
    assert model.list_api_models() == []


def test_build_services_passes_credentials_to_model(repo):
    sentinel = SimpleNamespace(name="creds")

    services = build_services(repo=repo, credentials=sentinel)

    assert services.model.credentials is sentinel



# ---- R2.2 batch 3: Supervision domain ---------------------------------------

def test_send_supervisor_question_falls_back_to_plain_message():
    sent: list[tuple[str, str]] = []
    supervisors: list[tuple[str, str, str | None]] = []
    supervisor = SimpleNamespace(
        supervisor_for_session=lambda sid: None,
        ask=lambda cid, q, target: supervisors.append((cid, q, target)),
    )
    service = SupervisionService(
        repo=SimpleNamespace(), supervisor=supervisor,
        send_message=lambda sid, text: sent.append((sid, text)),
    )

    service.send_supervisor_question("s1", "进度如何？")

    assert sent == [("s1", "进度如何？")]
    assert supervisors == []


def test_send_supervisor_question_routes_to_configured_supervisor():
    sent: list[tuple[str, str]] = []
    supervisors: list[tuple[str, str, str | None]] = []
    supervisor = SimpleNamespace(
        supervisor_for_session=lambda sid: {"id": "sup-1"},
        ask=lambda cid, q, target: supervisors.append((cid, q, target)),
    )
    service = SupervisionService(
        repo=SimpleNamespace(), supervisor=supervisor,
        send_message=lambda sid, text: sent.append((sid, text)),
    )

    service.send_supervisor_question("s1", "查一下", "s2")

    assert supervisors == [("sup-1", "查一下", "s2")]
    assert sent == []


def test_send_supervisor_question_without_channel_raises():
    supervisor = SimpleNamespace(supervisor_for_session=lambda sid: None)
    service = SupervisionService(repo=SimpleNamespace(), supervisor=supervisor)

    with pytest.raises(RuntimeError, match="未注入消息通道"):
        service.send_supervisor_question("s1", "hi")


def test_build_services_wires_supervisor_ports(repo):
    supervisor = SimpleNamespace(name="sup")

    def send_message(sid, text):
        return None

    services = build_services(repo=repo, supervisor=supervisor, send_message=send_message)

    assert services.supervision.supervisor is supervisor
    assert services.supervision._send_message is send_message


# ---- R2.2 batch 4: Session domain -------------------------------------------

def test_facade_delegates_session_surface(repo):
    service = AppService(
        repo=repo,
        credentials=SimpleNamespace(),
        conversations=SimpleNamespace(),
        event_bus=EventBus(),
        runtime=SimpleNamespace(
            ensure_worker=lambda sid: None,
            index_builder=SimpleNamespace(state_for=lambda ws: {"phase": "idle"}),
        ),
        memory=SimpleNamespace(),
    )
    calls: list[str] = []
    session_service = service.services.session
    session_service.list_sessions = lambda **kw: calls.append("list") or []
    session_service.get_session = lambda sid: calls.append(f"get:{sid}") or None
    session_service.create_session = lambda **kw: calls.append(f"create:{kw['name']}") or "session"
    session_service.update_session = lambda s: calls.append(f"update:{s}") or "session"
    session_service.archive_session = lambda sid: calls.append(f"archive:{sid}")
    session_service.unarchive_session = lambda sid, restore_subscriptions=False: calls.append(
        f"unarchive:{sid}:{restore_subscriptions}"
    )

    assert service.list_sessions() == []
    assert service.get_session("s1") is None
    assert service.create_session(name="S1") == "session"
    assert service.update_session("obj") == "session"
    service.archive_session("s1")
    service.unarchive_session("s1", restore_subscriptions=True)

    assert calls == [
        "list",
        "get:s1",
        "create:S1",
        "update:obj",
        "archive:s1",
        "unarchive:s1:True",
    ]


def test_facade_revoke_helper_uses_session_service(repo):
    service = AppService(
        repo=repo,
        credentials=SimpleNamespace(),
        conversations=SimpleNamespace(),
        event_bus=EventBus(),
        runtime=SimpleNamespace(
            ensure_worker=lambda sid: None,
            index_builder=SimpleNamespace(state_for=lambda ws: {"phase": "idle"}),
        ),
        memory=SimpleNamespace(),
    )
    calls: list[str] = []
    service.services.session.revoke_workspace_scoped_permissions = (
        lambda session: calls.append(session) or ["write"]
    )

    assert service._revoke_workspace_scoped_permissions("sess-obj") == ["write"]
    assert calls == ["sess-obj"]


def test_services_expose_disjoint_public_methods():
    """``__getattr__`` picks the first service that owns a name.

    A shared public name would make the facade resolve to an arbitrary domain,
    so the split must stay free of collisions (``domain`` is the ServiceBase
    accessor and is never called through the facade).
    """
    services = {
        "model": ModelService,
        "task": TaskService,
        "supervision": SupervisionService,
        "session": SessionService,
        "memory": MemoryDomainService,
        "collaboration": CollaborationService,
        "harness": HarnessService,
    }
    owners: dict[str, list[str]] = {}
    for name, cls in services.items():
        for attr in vars(cls):
            if attr.startswith("_") or attr == "domain":
                continue
            owners.setdefault(attr, []).append(name)

    shared = {attr: where for attr, where in owners.items() if len(where) > 1}
    assert shared == {}


def test_facade_forwarding_is_resolved_per_call(repo):
    """No cached bound method: swapping a service method takes effect at once."""
    service = AppService(
        repo=repo,
        credentials=SimpleNamespace(),
        conversations=SimpleNamespace(),
        event_bus=EventBus(),
        runtime=SimpleNamespace(
            ensure_worker=lambda sid: None,
            index_builder=SimpleNamespace(state_for=lambda ws: {"phase": "idle"}),
        ),
        memory=SimpleNamespace(),
    )
    service.services.session.list_sessions = lambda **kw: ["first"]
    assert service.list_sessions() == ["first"]
    service.services.session.list_sessions = lambda **kw: ["second"]
    assert service.list_sessions() == ["second"]

    with pytest.raises(AttributeError):
        service.definitely_not_a_domain_method()
    with pytest.raises(AttributeError):
        service._not_a_private_helper()

