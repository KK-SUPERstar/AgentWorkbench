from __future__ import annotations

import asyncio
import json

from agent_workbench.adapters.web_profiles import WebSessionStore


class SessionDeletionService:
    def __init__(self, service):
        self.service = service
        self.db = service.repo.db
        self.lock = asyncio.Lock()

    @staticmethod
    def _mode_from_flag(keep_memory: bool) -> str:
        return "keep" if keep_memory else "purge_session_only"

    async def recover(self):
        pending = self.service.repo.session_deletions.pending()
        self.service.runtime.deleting_sessions.update(row["session_id"] for row in pending)
        for row in pending:
            try:
                await self.delete(
                    row["session_id"],
                    memory_mode=self._mode_from_flag(bool(row["keep_memory"])),
                )
            except Exception as exc:
                self.service.event_bus.emit("error", row["session_id"], message=f"会话删除待重试：{exc}")

    async def delete(self, sid: str, *, memory_mode: str = "purge_session_only", keep_memory: bool | None = None):
        async with self.lock:
            # Backward compatibility: legacy boolean callers map keep_memory
            # True -> keep, False -> purge_session_only.
            if keep_memory is not None:
                memory_mode = self._mode_from_flag(keep_memory)
            if memory_mode not in ("keep", "purge_session_only", "purge_all"):
                raise ValueError("memory_mode 必须是 keep / purge_session_only / purge_all")
            session = self.service.repo.sessions.get(sid)
            if session is None:
                return
            keep_flag = int(memory_mode == "keep")
            deletions = self.service.repo.session_deletions
            deletions.ensure(sid, keep_flag)
            # Retry the originally confirmed choice, including after process restart.
            original_choice = deletions.keep_memory_choice(sid)

            if bool(original_choice) != bool(keep_flag):
                mode = "保留" if original_choice else "抹除"
                raise ValueError(f"上次已确认{mode}会话专属记忆，请按原选项重试。")
            self._purge_memory_m0(sid, memory_mode)
            runtime = self.service.runtime
            runtime.deleting_sessions.add(sid)
            worker = runtime.workers.get(sid)
            if worker:
                await worker.shutdown()
                runtime.workers.pop(sid, None)

            memory = self.service.memory
            prefix = memory.session_scope(sid) + "/"
            records = await memory.list_records(prefix)
            if memory_mode == "keep" and records:
                files = {r.path.removeprefix(prefix): r.content for r in records}
                deletions.add_archive(
                    sid, session.name, session.agent_snapshot.get("name", ""),
                    session.workspace_path or "", json.dumps(files, ensure_ascii=False),
                )
            for record in records:
                await memory.store.delete(record.path, expected_version=record.version)
            await self.service.conversations.reset(sid)
            from agent_workbench.adapters.codex_native import CodexThreadStore

            CodexThreadStore().clear(sid)
            WebSessionStore().clear(sid)
            collaborations = deletions.collaboration_ids(sid)
            deletions.finish(sid)
            for row in collaborations:
                cid = row["collaboration_id"]
                runtime.signals.close(cid)
                remaining = self.service.repo.collaborations.get(cid)
                if remaining and remaining.status in ("running", "paused"):
                    runtime.signals.open(remaining)
            runtime.deleting_sessions.discard(sid)
            self.service.event_bus.emit("session_deleted", sid)

    def _purge_memory_m0(self, sid: str, memory_mode: str) -> None:
        """Long-term memory cleanup for session deletion (M0 tables).

        - keep: nothing touched.
        - purge_session_only: delete the session's own space entries and all of
          its grants; project/workgroup shared entries are preserved.
        - purge_all: additionally archive the session space; shared spaces still
          untouched.
        """
        if memory_mode == "keep":
            return
        repo = self.service.repo
        space = repo.memory.spaces.find("session", owner_id=sid)
        space_id = space["id"] if space else None
        if space is not None:
            repo.memory.entries.delete_for_space(space_id)
        repo.memory.grants.delete_for_session(sid)
        if memory_mode == "purge_all" and space is not None:
            repo.memory.spaces.archive(space_id)
        repo.memory.access_log.add(
            session_id=sid, space_id=space_id, action="delete",
            reason=f"会话删除：{memory_mode}", source="policy",
        )

    def archives(self):
        return self.service.repo.session_deletions.archives()

    def purge_archive(self, sid):
        self.service.repo.session_deletions.purge_archive(sid)

    def archive_import_targets(self) -> list[dict[str, str]]:
        """Valid archive-import scopes; import validation and UI use this one list."""
        service = self.service
        targets: list[dict[str, str]] = []
        for session in service.list_sessions():
            if session.id in service.runtime.deleting_sessions:
                continue
            targets.append({
                "scope": service.memory.session_scope(session.id),
                "label": f"会话：{session.name}",
                "kind": "session",
                "id": session.id,
            })
        for agent in service.list_agents():
            targets.append({
                "scope": f"agent-{agent.id}",
                "label": f"Agent：{agent.name}",
                "kind": "agent",
                "id": agent.id,
            })
        return targets

    async def import_archive(self, sid, target_scope):
        async with self.lock:
            service = self.service
            allowed = {target["scope"] for target in self.archive_import_targets()}
            if target_scope not in allowed:
                raise ValueError("请选择有效会话或 Agent")
            archive = next(a for a in self.archives() if a["session_id"] == sid)
            store = service.memory.store
            missing = {}
            for relative, content in json.loads(archive["files_json"]).items():
                path = f"{target_scope}/{relative}"
                current = await store.read(path, max_chars=len(content) + 1)
                if current and current.content == content:
                    continue
                if current:
                    raise ValueError(f"目标已有同名记忆：{relative}")
                missing[path] = content
            for path, content in missing.items():
                await store.write_with_metadata(path, content, expected_version=None,
                                                metadata={"scope": target_scope})

