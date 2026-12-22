"""Phase 1b permission scope enforcement tests (Migration 38)."""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_workbench.application.services.permissions import PermissionService
from agent_workbench.domain.entities import ModelConfig, Session
from agent_workbench.runtime.events import EventBus
from agent_workbench.runtime.permission_scope import (
    grant_is_active,
    normalize_scope,
    resolve_permission_decision,
    scope_allows_path,
)
from agent_workbench.storage.database import Database
from agent_workbench.storage.migrations import apply_migrations
from agent_workbench.storage.repositories import Repository
from agent_workbench.tools.context import SessionDeps
from agent_workbench.tools.workspace_tools import apply_patch, run_command, write_file


def _setup(tmp_path: Path):
    db = Database(tmp_path / "perm1b.db")
    result = apply_migrations(db)
    assert 38 in result.applied
    repo = Repository(db)
    model = repo.models.create(ModelConfig(
        id="m1", display_name="T", provider="deepseek",
        base_url="https://api.deepseek.com", model_id="deepseek-chat", context_limit=8000,
    ))
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    for sid in ("s_producer", "s_other", "s_broad", "s_term", "s_term_broad"):
        repo.sessions.create(Session(
            id=sid, name=sid, model_config_id=model.id, model_snapshot=model.snapshot(),
            workspace_path=str(ws),
            permissions={"read": True, "write": False, "terminal": False},
        ))
    events: list = []
    bus = EventBus()
    bus.subscribe(events.append)
    svc = PermissionService(repo=repo, event_bus=bus)
    return repo, svc, events, ws


def _approve_scope(svc: PermissionService, session_id: str, permission: str, scope):
    req = svc.request_permission(
        session_id, permission, reason="phase1b test", scope=scope,
    )["request"]
    return svc.approve_request(req["id"], decided_by="user", reason="ok")["grant_id"]


class _FakeWorkspace:
    def __init__(self) -> None:
        self.runs: list[str] = []

    async def read_text(self, path: str) -> str:
        return Path(path).read_text(encoding="utf-8")

    async def write_text(self, path: str, content: str) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    async def run(self, command: str, *, shell: bool = True, cwd: str | None = None,
                  timeout: float | None = None):
        self.runs.append(command)
        return SimpleNamespace(exit_code=0, stdout="ran", stderr="")


def _deps(repo: Repository, session_id: str, *, snapshot: dict[str, bool] | None = None,
          audit: list | None = None) -> SessionDeps:
    session = repo.sessions.get(session_id)
    assert session is not None
    perms = dict(session.permissions) if snapshot is None else dict(snapshot)
    return SessionDeps(
        session_id=session_id,
        session_name=session_id,
        workspace_root=Path(session.workspace_path),
        permissions=perms,
        attachments_dir=Path(session.workspace_path) / "attachments",
        permission_repo=repo.permissions,
        session_repo=repo.sessions,
        tool_grant_audit=(
            (lambda call_id, meta: audit.append({"call_id": call_id, **meta}))
            if audit is not None else None
        ),
    )


def _ctx(deps: SessionDeps, workspace: _FakeWorkspace | None = None):
    return SimpleNamespace(deps=deps, workspace=workspace or _FakeWorkspace())


def test_scope_normalization_and_path_matching(tmp_path: Path):
    root = tmp_path / "ws"
    root.mkdir()
    with pytest.raises(ValueError):
        normalize_scope({"paths": ["../escape.md"]})
    with pytest.raises(ValueError):
        normalize_scope({"paths": ["/etc/passwd"]})
    with pytest.raises(ValueError):
        normalize_scope({"paths": ["C:/Windows/system.ini"]})
    with pytest.raises(ValueError):
        normalize_scope({"paths": []})
    with pytest.raises(ValueError):
        normalize_scope({"paths": ["docs/**"], "unknown": 1})
    with pytest.raises(ValueError, match="工作区不一致"):
        normalize_scope({"paths": ["docs/**"], "workspace_path": str(tmp_path / "other")},
                        workspace_root=root)

    scope = normalize_scope({"paths": ["docs/**", "src/*.py"]}, workspace_root=root)
    assert scope == {"paths": ["docs/**", "src/*.py"]}
    assert scope_allows_path(scope, "docs/a.md", workspace_root=root)
    assert scope_allows_path(scope, "docs/design/deep/a.md", workspace_root=root)
    assert scope_allows_path(scope, "src/a.py", workspace_root=root)
    assert not scope_allows_path(scope, "src/sub/a.py", workspace_root=root)
    assert not scope_allows_path(scope, "docs2/a.md", workspace_root=root)
    assert not scope_allows_path(scope, "../outside.md", workspace_root=root)
    # 无通配符的目录路径覆盖其子树
    assert scope_allows_path({"paths": ["notes"]}, "notes/a/b.md", workspace_root=root)
    # 旧授权 scope=NULL 仍为全量
    assert scope_allows_path(None, "anything.txt", workspace_root=root)


@pytest.mark.asyncio
async def test_request_scope_validated_and_copied_to_grant(tmp_path: Path):
    repo, svc, events, _ = _setup(tmp_path)
    with pytest.raises(ValueError):
        svc.request_permission("s_producer", "write", reason="bad", scope={"paths": ["../x"]})
    assert repo.permissions.list_requests() == []

    grant_id = _approve_scope(svc, "s_producer", "write", {"paths": ["docs/**"]})
    grant = repo.permissions.get_grant(grant_id)
    assert grant["scope"] == {"paths": ["docs/**"]}
    assert grant["legacy_broad_grant"] is False
    assert repo.sessions.get("s_producer").permissions["write"] is True
    granted = [e for e in events if e.kind == "permission.granted"][-1]
    assert granted.data["scope"] == {"paths": ["docs/**"]}


def test_expired_grant_is_lazy_checked_and_clears_session_flag(tmp_path: Path):
    repo, svc, events, _ = _setup(tmp_path)
    past = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat(timespec="milliseconds")
    future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(timespec="milliseconds")
    session = repo.sessions.get("s_producer")
    assert session is not None
    perms = dict(session.permissions)
    perms["write"] = True
    session.permissions = perms
    repo.sessions.update(session)
    grant = repo.permissions.create_grant(
        session_id="s_producer", permission="write", granted_by="user", reason="expired",
        scope={"paths": ["docs/**"]}, expires_at=past,
    )
    assert grant_is_active(grant) is False
    decision = resolve_permission_decision(
        permission_repo=repo.permissions, session_repo=repo.sessions,
        session_id="s_producer", permission="write", session_flag=True,
        workspace_root=Path(session.workspace_path), target=Path(session.workspace_path) / "docs/a.md",
    )
    assert decision.allowed is False and decision.expired is True

    rows = svc.list_grants("s_producer")
    assert rows and rows[0]["expired"] is True
    assert repo.sessions.get("s_producer").permissions["write"] is False
    assert svc.sweep_expired_grants() == []  # 已同步，重复 sweep 无新增

    # 未过期 grant 仍有效
    active = repo.permissions.create_grant(
        session_id="s_other", permission="write", granted_by="user", reason="active",
        scope={"paths": ["docs/**"]}, expires_at=future,
    )
    assert grant_is_active(active) is True


@pytest.mark.asyncio
async def test_write_file_scope_inside_outside_and_revoke_mid_turn(tmp_path: Path):
    repo, svc, _, ws = _setup(tmp_path)
    grant_id = _approve_scope(svc, "s_producer", "write", {"paths": ["docs/**"]})
    deps = _deps(repo, "s_producer")
    ctx = _ctx(deps)

    outside = json.loads(await write_file(ctx, "src/out.txt", "no"))
    assert outside["status"] == "denied" and "scope" in outside["error"]
    assert outside["grant_id"] == grant_id
    assert not (ws / "src/out.txt").exists()

    inside = json.loads(await write_file(ctx, "docs/design/a.md", "ok"))
    assert inside["status"] == "success" and inside["grant_id"] == grant_id
    assert (ws / "docs/design/a.md").read_text(encoding="utf-8") == "ok"

    # 回合开始后撤销：同一 deps/permissions 快照下下一次调用立即被拒并标记 mid-turn。
    svc.revoke_grant(grant_id, actor="user", reason="revoke mid turn")
    revoked = json.loads(await write_file(ctx, "docs/design/b.md", "late"))
    assert revoked["status"] == "denied"
    assert revoked.get("grant_revoked_mid_turn") is True
    assert revoked["grant_id"] == grant_id
    assert not (ws / "docs/design/b.md").exists()


@pytest.mark.asyncio
async def test_broad_legacy_grant_still_allows_whole_workspace(tmp_path: Path):
    repo, svc, _, ws = _setup(tmp_path)
    broad_id = _approve_scope(svc, "s_broad", "write", None)
    assert repo.permissions.get_grant(broad_id)["scope"] is None
    ctx = _ctx(_deps(repo, "s_broad"))
    result = json.loads(await write_file(ctx, "src/any.txt", "hello"))
    assert result["status"] == "success" and result["grant_id"] == broad_id
    assert (ws / "src/any.txt").exists()


@pytest.mark.asyncio
async def test_session_boolean_override_without_grants_stays_broad(tmp_path: Path):
    """group_tool_policy 放大的权限只在 deps 快照里为 True、DB 无 grant 行时应保持全量。"""
    repo, _, _, ws = _setup(tmp_path)
    # s_broad 的 DB session.permissions.write 仍为 False（未走 grant 审批）。
    ctx = _ctx(_deps(repo, "s_broad", snapshot={"read": True, "write": True, "terminal": False}))
    result = json.loads(await write_file(ctx, "src/group_policy.txt", "ok"))
    assert result["status"] == "success"
    assert (ws / "src/group_policy.txt").read_text(encoding="utf-8") == "ok"


@pytest.mark.asyncio
async def test_apply_patch_validates_every_target_path_before_writing(tmp_path: Path):
    repo, svc, _, ws = _setup(tmp_path)
    grant_id = _approve_scope(svc, "s_producer", "write", {"paths": ["docs/**"]})
    target = ws / "docs/a.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("old\n", encoding="utf-8")
    ctx = _ctx(_deps(repo, "s_producer"))

    # diff 头声明了越界路径 → 整包拒绝，连显式目标也不修改
    evil_patch = (
        "--- a/src/evil.py\n+++ b/src/evil.py\n@@ -1 +1 @@\n-x\n+y\n"
    )
    denied = json.loads(await apply_patch(ctx, "docs/a.md", evil_patch))
    assert denied["status"] == "denied" and denied["grant_id"] == grant_id
    assert target.read_text(encoding="utf-8") == "old\n"

    # 显式路径越界同样拒绝
    bad_target = json.loads(await apply_patch(
        ctx, "src/evil.py", "--- a/src/evil.py\n+++ b/src/evil.py\n@@ -1 +1 @@\n-x\n+y\n",
    ))
    assert bad_target["status"] == "denied"
    assert not (ws / "src/evil.py").exists()

    # 全部目标在 scope 内才应用
    ok_patch = "--- a/docs/a.md\n+++ b/docs/a.md\n@@ -1 +1 @@\n-old\n+new\n"
    ok = json.loads(await apply_patch(ctx, "docs/a.md", ok_patch))
    assert ok["status"] == "success" and ok["grant_id"] == grant_id
    assert target.read_text(encoding="utf-8") == "new\n"


@pytest.mark.asyncio
async def test_run_command_denied_under_restricted_scope_and_allowed_broad(tmp_path: Path):
    repo, svc, _, _ = _setup(tmp_path)
    restricted_id = _approve_scope(svc, "s_term", "terminal", {"paths": ["docs/**"]})
    fake = _FakeWorkspace()
    ctx = _ctx(_deps(repo, "s_term"), fake)
    denied = json.loads(await run_command(ctx, "echo hi"))
    assert denied["status"] == "denied"
    assert "受限 scope" in denied["error"] and "终端" in denied["error"]
    assert denied["grant_id"] == restricted_id
    assert fake.runs == []

    broad_id = _approve_scope(svc, "s_term_broad", "terminal", None)
    fake2 = _FakeWorkspace()
    ctx2 = _ctx(_deps(repo, "s_term_broad"), fake2)
    allowed = json.loads(await run_command(ctx2, "echo hi"))
    assert allowed["status"] == "success" and allowed["grant_id"] == broad_id
    assert fake2.runs == ["echo hi"]

    # 回合中途撤销 broad grant → 立即拒绝并带 mid-turn 标记
    svc.revoke_grant(broad_id, actor="user", reason="stop")
    revoked = json.loads(await run_command(ctx2, "echo again"))
    assert revoked["status"] == "denied"
    assert revoked.get("grant_revoked_mid_turn") is True
    assert revoked["grant_id"] == broad_id
    assert fake2.runs == ["echo hi"]


@pytest.mark.skipif(sys.platform != "win32", reason="WindowsWorkspace capability is Windows-only")
def test_read_file_hook_blocks_out_of_scope_and_records_grant(tmp_path: Path, monkeypatch):
    import agent_workbench.runtime.agent_builder as builder
    from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
    from pydantic_ai.models.function import AgentInfo, FunctionModel
    from pydantic_ai.usage import UsageLimits

    root = tmp_path / "ws"
    (root / "docs").mkdir(parents=True)
    (root / "src").mkdir()
    (root / "docs/a.txt").write_text("alpha\n", encoding="utf-8")
    (root / "src/b.txt").write_text("secret\n", encoding="utf-8")

    repo, svc, _, _ = _setup(tmp_path)
    session = repo.sessions.get("s_producer")
    assert session is not None
    grant = repo.permissions.create_grant(
        session_id="s_producer", permission="read", granted_by="user", reason="scoped read",
        scope={"paths": ["docs/**"]},
    )
    session.workspace_path = str(root)
    session.permissions = {"read": True, "write": False, "terminal": False}
    repo.sessions.update(session)

    rounds = {"n": 0}

    def model_fn(messages, info: AgentInfo):
        rounds["n"] += 1
        if rounds["n"] == 1:
            return ModelResponse(parts=[
                ToolCallPart("read_file", {"path": "docs/a.txt"}, tool_call_id="c1"),
            ])
        if rounds["n"] == 2:
            return ModelResponse(parts=[
                ToolCallPart("read_file", {"path": "src/b.txt"}, tool_call_id="c2"),
            ])
        return ModelResponse(parts=[TextPart("done")])

    monkeypatch.setattr(builder, "build_model", lambda *a, **k: FunctionModel(model_fn))
    model_config = ModelConfig(
        id="m1", display_name="T", provider="openai", base_url="", model_id="x",
        context_limit=8000,
    )
    audit: list = []
    deps = _deps(repo, "s_producer", snapshot={"read": True, "write": False, "terminal": False},
                 audit=audit)
    agent = builder.build_agent(session, model_config, "k", deps)
    result = asyncio.run(agent.run("read two", deps=deps, usage_limits=UsageLimits(request_limit=6)))
    assert str(result.output) == "done"

    returns = [
        part for message in result.all_messages() for part in message.parts
        if type(part).__name__ == "ReadFileReturnPart"
    ]
    contents = [part.content for part in returns]
    assert any(isinstance(c, str) and c.startswith("[docs/a.txt |") for c in contents)
    denied = next(c for c in contents if isinstance(c, str) and '"status":"denied"' in c)
    denied_payload = json.loads(denied)
    assert "scope" in denied_payload["error"] and denied_payload["grant_id"] == grant["id"]
    assert any(
        item.get("call_id") == "c1" and item.get("grant_id") == grant["id"]
        for item in audit if isinstance(item, dict)
    )


@pytest.mark.asyncio
async def test_execution_pipeline_persists_grant_id_and_mid_turn_flag(tmp_path: Path):
    from agent_workbench.runtime.conversation import ConversationManager
    from agent_workbench.runtime.manager import RuntimeManager
    from agent_workbench.runtime.memory import MemoryService
    from agent_workbench.runtime.session_worker import SessionWorker
    from agent_workbench.security.credentials import CredentialStore

    repo, _, _, _ = _setup(tmp_path)
    bus = EventBus()
    bus.set_journal(repo.events)
    manager = RuntimeManager(
        repo=repo,
        credentials=CredentialStore(repo.secrets),
        event_bus=bus,
        conversations=ConversationManager(tmp_path / "conversations.db"),
        memory=MemoryService(tmp_path / "memory.db", project_id="test"),
    )
    worker = SessionWorker(
        session_id="s_producer", repo=repo, bus=manager.bus, event_bus=manager.event_bus,
        conversations=manager.conversations, credentials=manager.credentials,
        manager=manager, inference_semaphore=asyncio.Semaphore(1),
    )
    try:
        turn = repo.turns.create(
            turn_id="t1", session_id="s_producer", trigger="user", chain_depth=0,
            trace_id="tr", correlation_id="tr", root_turn_id="t1", status="running",
        )
        pipeline = worker._pipeline
        pipeline.on_tool_call(turn, {
            "call_id": "call-1", "tool_name": "write_file",
            "args": {"path": "docs/design/a.md", "content": "x"},
        })
        worker._tool_grant_meta["call-1"] = {
            "grant_id": "perm_scope_1", "grant_revoked_mid_turn": True,
        }
        pipeline.on_tool_result(turn, {
            "call_id": "call-1", "tool_name": "write_file",
            "content": json.dumps({
                "status": "denied", "tool": "write_file",
                "error": "grant_revoked_mid_turn", "grant_id": "perm_scope_1",
                "grant_revoked_mid_turn": True,
            }),
            "outcome": "denied",
        })
        rows = repo.tool_calls.list_by_turn("t1")
        assert len(rows) == 1
        assert rows[0].status == "denied"
        assert rows[0].grant_id == "perm_scope_1"
        assert rows[0].grant_revoked_mid_turn is True
    finally:
        await manager.shutdown()