"""Application facade: the composition root of the R2 domain services.

After R2.2 the facade keeps no domain logic. It builds the services, owns the
runtime-owned providers, and forwards any unknown attribute to the service that
implements it. Two surfaces stay explicit on purpose:

- the harness reads whose signatures are frozen by tests and by the Flutter
  client contract;
- the handful of private helpers that other application modules call by name.

Anything else resolves through ``__getattr__`` — one lookup per call, no cached
bound methods, so tests and callers that swap ``services.<domain>.<method>`` keep
working.
"""

from __future__ import annotations

from typing import Any

import os
from pathlib import Path

from agent_workbench.config import (
    DEFAULT_MAX_CONCURRENT_INFERENCE,
    app_data_dir,
    conversations_db_path,
    db_path,
    ensure_dirs,
    memory_dir,
)
from agent_workbench.application.memory_policy import MemoryAccessPolicy
from agent_workbench.application.service_base import resolve_workspace
from agent_workbench.application.services import build_services
from agent_workbench.runtime.conversation import ConversationManager
from agent_workbench.runtime.events import EventBus
from agent_workbench.runtime.execution_recorder import ExecutionEventRecorder
from agent_workbench.runtime.manager import RuntimeManager
from agent_workbench.runtime.memory import MemoryService
from agent_workbench.runtime.supervisor import SupervisorService
from agent_workbench.security.credentials import CredentialStore
from agent_workbench.storage.database import Database
from agent_workbench.storage.migrations import apply_migrations
from agent_workbench.storage.repositories import Repository


class _CanvasResolver:
    """把 session_id 解析成画布所需的会话/工作区/权限（服务端重新核验）。"""

    def __init__(self, repo: Repository):
        self.repo = repo

    def resolve(self, session_id: str) -> dict:
        session = self.repo.sessions.get(session_id)
        if session is None or session.archived:
            raise KeyError("会话不存在或已归档")
        if not session.workspace_path:
            raise ValueError("会话没有工作区，不允许图谱/画布操作")
        permissions = dict(session.permissions or {})
        return {
            "conversation_id": f"direct:{session.id}",
            "workspace_id": _workspace_id(session.workspace_path),
            "workspace_root": session.workspace_path,
            "permissions": permissions,
        }


def _workspace_id(workspace_root: str | None) -> str:
    """canonical root → 确定性 workspace_id（规格 §6.1）。"""
    import hashlib

    from agent_workbench.codegraph.snapshot import build_manifest
    from pathlib import Path

    root = Path(str(workspace_root)).resolve()
    digest = hashlib.sha256(str(root).lower().encode()).hexdigest()[:16]
    return "w_" + digest


class AppService:
    """Use-case facade. UI code calls this; it never touches Pydantic AI directly."""

    # Route placeholders are model-side, but callers historically read them here.
    ROUTE_PLACEHOLDER_PROVIDERS = frozenset({"codex", "web"})
    CODEX_MODEL_ID = "codex-app-server"
    WEB_MODEL_ID = "web-browser"

    def __init__(
        self,
        *,
        repo: Repository,
        credentials: CredentialStore,
        conversations: ConversationManager,
        event_bus: EventBus,
        runtime: RuntimeManager,
        execution_recorder: ExecutionEventRecorder | None = None,
        memory: MemoryService | None = None,
    ):
        self.repo = repo
        self.credentials = credentials
        self.conversations = conversations
        self.event_bus = event_bus
        self.runtime = runtime
        self.execution_recorder = execution_recorder or ExecutionEventRecorder(repo, event_bus)
        self.memory = memory or runtime.memory
        self.memory_policy = MemoryAccessPolicy(self.repo)
        from agent_workbench.application.session_deletion import SessionDeletionService

        self.deletions = SessionDeletionService(self)
        self.supervisor = SupervisorService(self)
        self.services = build_services(
            repo=repo, runtime=runtime, event_bus=event_bus, credentials=credentials,
            supervisor=self.supervisor,
            # Lazy on purpose: services does not exist yet at this line.
            send_message=lambda sid, text: self.services.session.send_message(sid, text),
            memory=self.memory, memory_policy=self.memory_policy, deletions=self.deletions,
        )
        # Phase 1a：execution_pipeline 通过 RuntimeManager 取权限服务（request_permission）。
        try:
            runtime.permission_service = self.services.permissions
        except Exception:  # noqa: BLE001 - optional runtime attribute
            pass
        # 画布（会话右侧代码图谱/业务思维导图，规格 §7/§8）。
        from agent_workbench.application.services.canvas import CanvasService
        from agent_workbench.storage.canvas_repository import attach as attach_canvas

        attach_canvas(repo)
        self.canvas_repo = repo.canvas  # type: ignore[attr-defined]
        # V2：真实 CGC Worker Provider（CLI 子进程 + 隔离 context + 固定查询模板）。
        provider = None
        try:
            from agent_workbench.codegraph.cgc_worker import CgcWorker

            cgc_exe = os.environ.get("AGENT_WORKBENCH_CGC_EXE", "").strip() or \
                app_data_dir() / "tools" / "cgc-venv" / "Scripts" / "cgc.exe"
            if Path(str(cgc_exe)).is_file():
                provider = CgcWorker(executable=str(cgc_exe), data_root=app_data_dir())
        except Exception:  # noqa: BLE001 - provider 装配失败保持 None（安全禁用）
            provider = None
        self.canvas = CanvasService(
            self.canvas_repo, provider=provider,
            resolver=_CanvasResolver(repo), data_root=app_data_dir(),
            event_bus=event_bus,
        )
        # G4：AI 工具与 HTTP 共用同一 CanvasService 状态机。
        runtime.canvas_service = self.canvas  # type: ignore[attr-defined]

    def canvas_resolver(self, session_id: str) -> dict:
        """REST 用的会话解析（列表类接口无需 read 门禁，但必须真实存在）。"""
        session = self.repo.sessions.get(session_id)
        if session is None or session.archived:
            raise KeyError("会话不存在或已归档")
        return {
            "conversation_id": f"direct:{session.id}",
            "workspace_id": _workspace_id(session.workspace_path),
            "workspace_root": session.workspace_path,
        }

    def open_session_question(self, session_id: str) -> dict[str, Any] | None:
        return self.services.session.open_question(session_id)

    def send_message(self, session_id: str, text: str,
                      canvas_refs: list[dict] | None = None) -> None:
        """发送消息（规格 §12：画布引用先服务端核验，再进 Runtime）。"""
        if canvas_refs:
            canvas_refs = self.canvas.validate_canvas_refs(session_id, canvas_refs)
        self.services.session.send_message(session_id, text, canvas_refs=canvas_refs)

    @classmethod
    def create(cls) -> "AppService":
        ensure_dirs()
        db = Database(db_path())
        apply_migrations(db)
        repo = Repository(db)
        credentials = CredentialStore(repo.secrets)
        conversations = ConversationManager(conversations_db_path())
        event_bus = EventBus()
        event_bus.set_journal(repo.events)
        max_concurrent = int(
            repo.settings.get("max_concurrent_inference", str(DEFAULT_MAX_CONCURRENT_INFERENCE))
            or DEFAULT_MAX_CONCURRENT_INFERENCE
        )
        memory = MemoryService(
            memory_dir() / "memory.db",
            project_id=repo.settings.get("project_id", "default") or "default",
        )
        runtime = RuntimeManager(
            repo=repo,
            credentials=credentials,
            event_bus=event_bus,
            conversations=conversations,
            max_concurrent_inference=max_concurrent,
            memory=memory,
        )
        service = cls(
            repo=repo,
            credentials=credentials,
            conversations=conversations,
            event_bus=event_bus,
            runtime=runtime,
            memory=memory,
        )
        # Policy-gated injection: the service layer decides which spaces are
        # readable; the Agent never receives a memory tool. The record
        # provider persists deterministic turn summaries into the session space.
        runtime.memory_context_provider = service.memory_context
        runtime.memory_authorized_provider = service.memory_authorized
        runtime.memory_record_provider = service.record_turn_memory
        runtime.usage_record_provider = service.record_usage
        runtime.guard_settings_provider = service.harness_guard_settings
        return service

    async def start(self) -> None:
        await self.deletions.recover()
        await self.supervisor.start()
        await self.runtime.start()

    async def shutdown(self, drain_timeout: float = 30.0) -> None:
        # drain_timeout 转发给 RuntimeManager（在途轮次排空时限）；
        # 此前缺失该参数导致 shutdown(drain_timeout=…) TypeError + teardown 挂起。
        await self.supervisor.stop()
        await self.runtime.shutdown(drain_timeout=drain_timeout)
        # A10：审计是后台批量写，关机前把队列落盘，避免最后一批事件丢失。
        await self.execution_recorder.aclose()

    # ---- frozen signatures (tests and the Flutter client depend on them) --
    def harness_tool_capabilities(self) -> dict[str, Any]:
        """Delegates to :class:`HarnessService`; signature frozen."""
        return self.services.harness.harness_tool_capabilities()

    def harness_index_status(self, session_id: str) -> dict[str, Any]:
        """Delegates to :class:`HarnessService`; signature frozen."""
        return self.services.harness.harness_index_status(session_id)

    def latest_turn_error(self, session_id: str) -> dict[str, Any] | None:
        """Delegates to :class:`HarnessService`; signature frozen."""
        return self.services.harness.latest_turn_error(session_id)

    # ---- session deletion (lifecycle spans repos + runtime, stays here) ---
    async def delete_session(
        self,
        session_id: str,
        *,
        keep_memory: bool = True,
        memory_mode: str | None = None,
    ) -> None:
        """Delete a session.

        ``memory_mode`` selects long-term memory cleanup:
        - ``keep``: keep every entry and grant (default; legacy ``keep_memory=True``).
        - ``purge_session_only``: delete the session's own space entries and its
          grants; project/workgroup shared memory is untouched.
        - ``purge_all``: additionally archive the session space; shared
          project/workgroup memory is still preserved.
        """
        mode = memory_mode or ("keep" if keep_memory else "purge_session_only")
        if mode not in ("keep", "purge_session_only", "purge_all"):
            raise ValueError("memory_mode 必须是 keep / purge_session_only / purge_all")
        await self.deletions.delete(session_id, memory_mode=mode)

    # ---- app settings (repository-level, no domain service owns them) ----
    def get_setting(self, key: str, default: str | None = None) -> str | None:
        return self.repo.settings.get(key, default)

    def set_setting(self, key: str, value: str) -> None:
        self.repo.settings.set(key, value)

    # ---- private helpers other application modules call by name ----------
    @staticmethod
    def _resolve_workspace(workspace_path: str | None) -> str | None:
        return resolve_workspace(workspace_path)

    def _revoke_workspace_scoped_permissions(self, session: Any) -> list[str]:
        return self.services.session.revoke_workspace_scoped_permissions(session)

    # ---- delegation ------------------------------------------------------
    def __getattr__(self, name: str):
        """Resolve a domain method on whichever service owns it.

        No caching: callers and tests replace ``services.<domain>.<method>`` at
        runtime, so a cached bound method would silently go stale.
        """
        if name.startswith("_"):
            raise AttributeError(name)
        services = self.__dict__.get("services")
        if services is not None:
            for service in services.as_dict().values():
                candidate = getattr(service, name, None)
                if callable(candidate):
                    return candidate
        raise AttributeError(
            f"{type(self).__name__!s} has no attribute {name!r}"
        )
