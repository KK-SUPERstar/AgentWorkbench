"""Memory domain: legacy memory records plus the M0 spaces/entries/grants surface.

R2.2 batch 5. These methods are the only sanctioned memory control surface and
are deliberately not exposed as Agent tools: an Agent cannot grant, revoke,
migrate, inherit or delete its own memory.

``MemoryDomainService`` owns policy and projection; the actual file store stays
in ``runtime.memory.MemoryService`` (injected as ``memory``), so the two names
never describe the same object.
"""

from __future__ import annotations

import hashlib
from typing import Any

from agent_workbench.application.memory_policy import (
    MODES,
    MODE_TIMED,
    PERMISSIONS,
    READ,
    SPACE_KINDS,
    WRITE,
)
from agent_workbench.application.service_base import ServiceBase
from agent_workbench.domain.entities import utc_now
from agent_workbench.runtime.memory import MAX_INJECT_CHARS
from agent_workbench.utils.ids import new_id


class MemoryDomainService(ServiceBase):
    """Owns memory policy, the M0 control surface and the legacy projection."""

    domain = "memory"

    def __init__(
        self,
        *,
        repo: Any,
        runtime: Any | None = None,
        event_bus: Any | None = None,
        memory: Any | None = None,
        memory_policy: Any | None = None,
        deletions: Any | None = None,
    ) -> None:
        super().__init__(repo=repo, runtime=runtime, event_bus=event_bus)
        # The file store (runtime.memory.MemoryService), not this service.
        self.memory = memory
        self.memory_policy = memory_policy
        # Session deletion lock: memory edits must not race a deletion.
        self.deletions = deletions

    # ---- memory ---------------------------------------------------------
    async def list_memory_records(self, scope_prefix: str | None = None):
        return await self.memory.list_records(scope_prefix)

    async def read_memory(self, scope: str, name: str = "MEMORY.md"):
        return await self.memory.read(scope, name)

    def _check_memory_editable(self, scope: str) -> None:
        if scope.startswith("session-") and self.repo.session_deletions.exists(
            scope.removeprefix("session-")
        ):
            raise ValueError("会话正在删除或已删除")

    async def write_memory(self, scope: str, content: str, name: str = "MEMORY.md"):
        async with self.deletions.lock:
            self._check_memory_editable(scope)
            return await self.memory.write(scope, content, name)

    async def delete_memory(self, scope: str, name: str = "MEMORY.md") -> bool:
        async with self.deletions.lock:
            self._check_memory_editable(scope)
            return await self.memory.delete(scope, name)

    async def memory_context(self, *, session_id: str, task_id: str | None = None) -> str:
        """Policy-gated memory block injected into a run.

        Only spaces holding a valid read grant for the session are included,
        ordered workgroup > project > session. Every candidate space is
        decided through ``MemoryAccessPolicy``; denials are audited.
        """
        spaces = self._candidate_memory_spaces(session_id)
        labels = {"workgroup": "工作组记忆", "project": "项目记忆", "session": "会话记忆"}
        sections: list[str] = []
        for space in spaces:
            decision = self.memory_policy.decide(
                session_id, space["id"], READ,
                audit_action="inject", source="inject",
            )
            if not decision.allowed:
                continue
            entries = self.repo.memory.entries.list_active(space["id"])
            if not entries:
                continue
            body = self._render_memory_entries(entries)
            if body.strip():
                sections.append(f"## {labels[space['kind']]}\n{body}")
        return "\n\n".join(sections)

    def memory_authorized(self, session_id: str) -> bool:
        """Whether the session holds any unexpired read grant (capability gate)."""
        return self.memory_policy.any_read_grant(session_id)

    def memory_scope_choices(self) -> list[tuple[str, str]]:
        choices = [(self.memory.project_scope, "项目记忆")]
        for session in self.repo.sessions.list(include_archived=True):
            choices.append((self.memory.session_scope(session.id), f"会话：{session.name}"))
        for task in self.repo.tasks.list(limit=100):
            choices.append((self.memory.task_scope(task.id), f"共享任务：{task.title[:40]}"))
        return choices

    # ---- long-term memory M0: spaces / entries / grants / audit ---------
    #
    # NOTE: these service methods are the only sanctioned memory control
    # surface. They are deliberately NOT registered as Agent tools: the Agent
    # cannot grant, revoke, migrate, inherit, export or delete its own memory.

    @staticmethod
    def memory_space_scope(space: dict[str, Any]) -> str:
        return f"{space['kind']}-{space['id']}"

    @staticmethod
    def _content_hash(content: str) -> str:
        return hashlib.sha1(content.strip().encode("utf-8")).hexdigest()

    def _render_memory_entries(self, entries: list[dict[str, Any]]) -> str:
        blocks: list[str] = []
        for entry in entries:
            title = (entry.get("title") or "").strip()
            body = (entry.get("content") or "").strip()
            if not body:
                continue
            blocks.append(f"### {title}\n{body}" if title else body)
        return "\n\n".join(blocks)[:MAX_INJECT_CHARS]

    def _candidate_memory_spaces(self, session_id: str) -> list[dict[str, Any]]:
        """Active spaces eligible for injection, ordered workgroup > project > session."""
        spaces: list[dict[str, Any]] = []
        project = self.ensure_memory_space("project")
        spaces.append(project)
        session_space = self.ensure_memory_space("session", owner_id=session_id)
        spaces.append(session_space)
        for workgroup_id in self.repo.memory.workgroups.active_workgroups_for_session(session_id):
            space = self.repo.memory.spaces.get(workgroup_id)
            if space is not None and space["status"] == "active":
                spaces.append(space)
        order = {"workgroup": 0, "project": 1, "session": 2}
        spaces.sort(key=lambda s: order.get(s["kind"], 9))
        # De-duplicate by id, preserving order.
        seen: set[str] = set()
        unique: list[dict[str, Any]] = []
        for space in spaces:
            if space["id"] not in seen:
                seen.add(space["id"])
                unique.append(space)
        return unique

    # -- spaces -----------------------------------------------------------

    def ensure_memory_space(
        self,
        kind: str,
        owner_id: str | None = None,
        name: str | None = None,
        workgroup_id: str | None = None,
    ) -> dict[str, Any]:
        if kind not in SPACE_KINDS:
            raise ValueError("记忆空间类型必须是 session / project / workgroup")
        if kind == "session":
            if not owner_id:
                raise ValueError("会话空间需要 owner_id")
            space_id = owner_id
        elif kind == "project":
            space_id = owner_id or self.repo.settings.get("project_id", "default") or "default"
        else:
            space_id = owner_id or workgroup_id
            if not space_id:
                raise ValueError("工作组空间需要标识")
        return self.repo.memory.spaces.upsert(
            space_id, kind,
            owner_id=owner_id or space_id,
            name=name,
            workgroup_id=workgroup_id or (space_id if kind == "workgroup" else None),
        )

    def list_memory_spaces(self, kind: str | None = None) -> list[dict[str, Any]]:
        return self.repo.memory.spaces.list(kind=kind)

    def get_memory_space(self, space_id: str) -> dict[str, Any] | None:
        return self.repo.memory.spaces.get(space_id)

    def archive_memory_space(self, space_id: str) -> None:
        space = self.repo.memory.spaces.get(space_id)
        if space is None:
            raise KeyError("记忆空间不存在")
        self.repo.memory.spaces.archive(space_id)
        # Archiving revokes every grant on the space; history entries stay.
        revoked = self.repo.memory.grants.revoke(space_id=space_id)
        self.repo.memory.access_log.add(
            session_id=None, space_id=space_id, action="revoke",
            reason=f"空间归档，撤销 {revoked} 条授权", source="policy",
        )

    # -- entries ----------------------------------------------------------

    def list_memory_entries(
        self,
        space_id: str,
        *,
        query: str | None = None,
        kind: str | None = None,
        include_deleted: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        return self.repo.memory.entries.list(
            space_id, query=query, kind=kind, include_deleted=include_deleted,
            limit=limit, offset=offset,
        )

    def read_memory_entry(self, entry_id: str) -> dict[str, Any] | None:
        entry = self.repo.memory.entries.get(entry_id)
        if entry is not None:
            self.repo.memory.access_log.add(
                session_id=None, space_id=entry["space_id"], action="read",
                entry_id=entry_id, reason="人工读取条目", source="user",
            )
        return entry

    async def upsert_memory_entry(
        self,
        space_id: str,
        title: str,
        content: str,
        *,
        kind: str = "note",
        source: str = "auto",
        contributed_session_id: str | None = None,
        entry_id: str | None = None,
        actor_session_id: str | None = None,
    ) -> dict[str, Any]:
        space = self.repo.memory.spaces.get(space_id)
        if space is None:
            raise KeyError("记忆空间不存在")
        actor = actor_session_id or contributed_session_id
        decision = self.memory_policy.decide(
            actor, space_id, WRITE, reason="写入记忆条目", source=source,
        )
        if not decision.allowed:
            raise PermissionError(decision.reason)

        content = content.strip()
        if not content:
            raise ValueError("记忆内容不能为空")
        digest = self._content_hash(content)
        now_entry: dict[str, Any] | None = None
        if entry_id:
            now_entry = self.repo.memory.entries.get(entry_id)
            if now_entry is not None and now_entry["space_id"] != space_id:
                raise ValueError("条目不属于该空间")

        if now_entry is not None:
            self.repo.memory.entries.update(
                now_entry["id"], title=title.strip() or None,
                content=content, content_hash=digest,
            )
            entry = self.repo.memory.entries.get(now_entry["id"])
        else:
            entry = self.repo.memory.entries.create({
                "id": new_id("ment"),
                "space_id": space_id,
                "kind": kind,
                "title": title.strip() or None,
                "content": content,
                "source": source,
                "contributed_session_id": contributed_session_id,
                "content_hash": digest,
                "lineage_id": None,
            })
        self.repo.memory.access_log.add(
            session_id=actor, space_id=space_id, action="write",
            entry_id=entry["id"], reason=f"source={source}", source=source,
        )
        await self._rebuild_projection(space)
        return entry  # type: ignore[return-value]

    async def delete_memory_entry(self, entry_id: str, *, hard: bool = False) -> None:
        entry = self.repo.memory.entries.get(entry_id)
        if entry is None:
            return
        if hard:
            self.repo.memory.entries.hard_delete(entry_id)
            action = "delete"
            reason = "永久删除条目"
        else:
            self.repo.memory.entries.soft_delete(entry_id)
            action = "delete"
            reason = "软删除条目"
        self.repo.memory.access_log.add(
            session_id=None, space_id=entry["space_id"], action=action,
            entry_id=entry_id, reason=reason, source="user",
        )
        space = self.repo.memory.spaces.get(entry["space_id"])
        if space is not None:
            await self._rebuild_projection(space)

    async def restore_memory_entry(self, entry_id: str) -> dict[str, Any]:
        entry = self.repo.memory.entries.get(entry_id)
        if entry is None:
            raise KeyError("条目不存在")
        self.repo.memory.entries.restore(entry_id)
        self.repo.memory.access_log.add(
            session_id=None, space_id=entry["space_id"], action="read",
            entry_id=entry_id, reason="恢复已删除条目", source="user",
        )
        space = self.repo.memory.spaces.get(entry["space_id"])
        if space is not None:
            await self._rebuild_projection(space)
        return self.repo.memory.entries.get(entry_id)  # type: ignore[return-value]

    def search_memory(self, query: str, *, space_kind: str | None = None) -> list[dict[str, Any]]:
        if not query or not query.strip():
            return []
        return self.repo.memory.entries.search(query, space_kind=space_kind)

    # -- grants -----------------------------------------------------------

    def grant_memory_access(
        self,
        session_id: str,
        space_id: str,
        permission: str,
        mode: str,
        *,
        ttl_seconds: int | None = None,
        reason: str | None = None,
        granted_by: str = "user",
    ) -> dict[str, Any]:
        if self.repo.sessions.get(session_id) is None:
            raise KeyError("会话不存在")
        if self.repo.memory.spaces.get(space_id) is None:
            raise KeyError("记忆空间不存在")
        if permission not in PERMISSIONS:
            raise ValueError("授权权限必须是 read / write")
        if mode not in MODES:
            raise ValueError("授权模式必须是 once / timed / persistent")
        expires_at: str | None = None
        if mode == MODE_TIMED:
            if ttl_seconds is None or int(ttl_seconds) <= 0:
                raise ValueError("限时授权必须提供正的 ttl_seconds")
            from datetime import datetime, timezone

            expires_at = (
                datetime.now(timezone.utc).timestamp() + int(ttl_seconds)
            )
            expires_at = datetime.fromtimestamp(
                expires_at, tz=timezone.utc
            ).isoformat(timespec="milliseconds")
        grant = self.repo.memory.grants.upsert(
            grant_id=new_id("mgrant"), session_id=session_id, space_id=space_id,
            permission=permission, mode=mode, expires_at=expires_at,
            granted_by=granted_by, reason=reason,
        )
        self.repo.memory.access_log.add(
            session_id=session_id, space_id=space_id, action="grant",
            reason=reason or f"{permission}/{mode}", source=granted_by,
        )
        return grant

    def revoke_memory_access(
        self,
        *,
        grant_id: str | None = None,
        session_id: str | None = None,
        space_id: str | None = None,
        permission: str | None = None,
    ) -> int:
        affected = self.repo.memory.grants.list(
            session_id=session_id, space_id=space_id, permission=permission,
            include_revoked=False,
        )
        if grant_id:
            affected = [g for g in affected if g["id"] == grant_id]
        count = self.repo.memory.grants.revoke(
            grant_id=grant_id, session_id=session_id,
            space_id=space_id, permission=permission,
        )
        for grant in affected:
            self.repo.memory.access_log.add(
                session_id=grant["session_id"], space_id=grant["space_id"],
                action="revoke", reason="人工撤销授权", source="user",
            )
        return count

    def list_memory_grants(
        self,
        *,
        session_id: str | None = None,
        space_id: str | None = None,
        include_revoked: bool = False,
    ) -> list[dict[str, Any]]:
        return self.repo.memory.grants.list(
            session_id=session_id, space_id=space_id, include_revoked=include_revoked,
        )

    def _effective_grant(self, session_id: str, space_id: str, permission: str) -> dict[str, Any] | None:
        return self.memory_policy.effective_grant(session_id, space_id, permission)

    def prune_expired_memory_grants(self) -> int:
        """Revoke grants past their expiry (service maintenance, not an Agent tool)."""
        return self.repo.memory.grants.prune_expired(now_iso=utc_now())

    # -- audit ------------------------------------------------------------

    def list_memory_access_log(
        self,
        *,
        session_id: str | None = None,
        space_id: str | None = None,
        action: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        return self.repo.memory.access_log.list(
            session_id=session_id, space_id=space_id, action=action,
            limit=limit, offset=offset,
        )

    # -- inheritance / migration ------------------------------------------

    async def inherit_memory_entries(
        self,
        from_space: str,
        to_space: str,
        *,
        entry_ids: list[str] | None = None,
        mode: str = "inherit",
        actor_session: str | None = None,
    ) -> dict[str, Any]:
        if mode not in ("inherit", "transfer", "merge"):
            raise ValueError("继承模式必须是 inherit / transfer / merge")
        src = self.repo.memory.spaces.get(from_space)
        dst = self.repo.memory.spaces.get(to_space)
        if src is None or dst is None:
            raise KeyError("源或目标记忆空间不存在")
        if dst.get("status") == "archived":
            raise ValueError("目标记忆空间已归档，不能继承或迁移到该空间")
        candidates = self.repo.memory.entries.list(from_space, include_deleted=False)
        if entry_ids:
            wanted = set(entry_ids)
            candidates = [e for e in candidates if e["id"] in wanted]

        result: dict[str, Any] = {"copied": 0, "skipped": 0, "transferred": 0, "entries": []}
        for src_entry in candidates:
            digest = src_entry["content_hash"] or self._content_hash(src_entry["content"])
            if mode == "merge" and self.repo.memory.entries.content_hash_exists(to_space, digest):
                result["skipped"] += 1
                continue
            new_entry = self.repo.memory.entries.create({
                "id": new_id("ment"),
                "space_id": to_space,
                "kind": src_entry["kind"],
                "title": src_entry["title"],
                "content": src_entry["content"],
                "source": "inherit" if mode == "inherit" else "migrate",
                "contributed_session_id": src_entry["contributed_session_id"],
                "content_hash": digest,
                "lineage_id": src_entry["id"],
            })
            self.repo.memory.access_log.add(
                session_id=actor_session, space_id=to_space,
                action="inherit" if mode == "inherit" else "migrate",
                entry_id=new_entry["id"], reason=f"mode={mode}", source="inherit",
            )
            result["copied"] += 1
            result["entries"].append(new_entry["id"])
            if mode == "transfer":
                self.repo.memory.entries.soft_delete(src_entry["id"])
                self.repo.memory.access_log.add(
                    session_id=actor_session, space_id=from_space, action="delete",
                    entry_id=src_entry["id"], reason="transfer 后源条目软删", source="inherit",
                )
                result["transferred"] += 1
        await self._rebuild_projection(dst)
        if mode == "transfer":
            await self._rebuild_projection(src)
        return result

    # -- workgroups -------------------------------------------------------

    def add_workgroup_member(self, workgroup_id: str, session_id: str, role: str = "member") -> None:
        if self.repo.sessions.get(session_id) is None:
            raise KeyError("会话不存在")
        self.ensure_memory_space("workgroup", owner_id=workgroup_id)
        self.repo.memory.workgroups.add_member(workgroup_id, session_id, role)

    def remove_workgroup_member(self, workgroup_id: str, session_id: str) -> None:
        self.repo.memory.workgroups.remove_member(workgroup_id, session_id)
        # Leaving revokes the member's grants on that workgroup space; history
        # entries and the membership row (left_at) are preserved.
        self.repo.memory.grants.revoke(space_id=workgroup_id, session_id=session_id)
        self.repo.memory.access_log.add(
            session_id=session_id, space_id=workgroup_id, action="revoke",
            reason="退出工作组，撤销记忆授权", source="policy",
        )

    def list_workgroup_members(
        self, workgroup_id: str, *, active_only: bool = True
    ) -> list[dict[str, Any]]:
        return self.repo.memory.workgroups.list_members(workgroup_id, active_only=active_only)

    # -- settings (service-only; never registered as Agent tools) -------

    def memory_settings(self) -> dict[str, Any]:
        settings = {"auto_record": True}
        settings.update(self.repo.memory.settings.all())
        return settings

    def update_memory_settings(self, *, auto_record: bool | None = None, **changes: Any) -> None:
        if auto_record is not None:
            self.repo.memory.settings.set("auto_record", bool(auto_record))
        for key, value in changes.items():
            self.repo.memory.settings.set(key, value)

    # -- automatic turn recording (Runtime-owned, deterministic) ----------

    async def record_turn_memory(
        self,
        *,
        session_id: str,
        turn_id: str,
        user_text: str,
        assistant_text: str,
        tool_names: list[str] | None = None,
    ) -> dict[str, Any] | None:
        """Persist one deterministic turn summary into the session's own space.

        Owned by the Runtime: the session space is decided here, the Agent
        cannot pick a target space, and no grant is created (the entry stays
        invisible to injection until a human grants read access). No upstream
        model is called; the digest is a fixed structured summary.

        Returns the created entry, or ``None`` when auto-record is disabled.
        Callers catch failures and only surface an error event; a write failure
        must not block turn finalization.
        """
        if not self.memory_settings().get("auto_record", True):
            return None
        space = self.ensure_memory_space("session", owner_id=session_id)

        user_lines = (user_text or "").strip().splitlines()
        title_line = user_lines[0].strip() if user_lines else ""
        title = title_line[:60] or "本轮对话"
        user_first = (user_lines[0].strip() if user_lines else "")[:300]
        assistant = (assistant_text or "").strip()
        assistant_part = assistant[:500] if assistant else "（本轮无文本输出）"
        tools = ", ".join(dict.fromkeys(str(t) for t in (tool_names or []))) or "无"
        content = (
            f"turn_id: {turn_id}\n"
            f"用户诉求：{user_first}\n"
            f"助手回复：{assistant_part}\n"
            f"本轮工具：{tools}"
        )[:1200]

        return await self.upsert_memory_entry(
            space["id"], title, content,
            kind="turn_summary", source="auto",
            contributed_session_id=session_id, actor_session_id=session_id,
        )

    # -- legacy projection sync -------------------------------------------

    async def _rebuild_projection(self, space: dict[str, Any]) -> None:
        """Render entries into the legacy official-store projection (best effort)."""
        entries = self.repo.memory.entries.list_active(space["id"])
        body = self._render_memory_entries(entries)
        scope = self.memory_space_scope(space)
        try:
            if body.strip():
                await self.memory.write(scope, body)
            else:
                await self.memory.delete(scope)
        except Exception:  # noqa: BLE001 - projection is a cache, never block the write
            pass
