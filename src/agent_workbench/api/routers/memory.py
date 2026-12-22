"""Long-term memory endpoints: spaces, entries, grants, audit, inheritance, files."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from agent_workbench.api.deps import get_log, get_service
from agent_workbench.api.schemas import (
    MemoryEntryPayload,
    MemoryFilePayload,
    MemoryGrantPayload,
    MemoryInheritPayload,
    MemoryMemberPayload,
    MemorySpacePayload,
)
from agent_workbench.api.serializers import items, to_jsonable
from agent_workbench.application.service import AppService

router = APIRouter(prefix="/memory", tags=["memory"])


# ---- spaces -------------------------------------------------------------
@router.get("/spaces")
async def list_spaces(kind: str | None = Query(default=None), service: AppService = Depends(get_service)) -> dict:
    return items(service.list_memory_spaces(kind=kind))


@router.post("/spaces")
async def ensure_space(payload: MemorySpacePayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    space = service.ensure_memory_space(
        payload.kind, owner_id=payload.owner_id, name=payload.name, workgroup_id=payload.workgroup_id,
    )
    log.write("audit", "memory_space_ensured", space_id=space.get("id"), kind=payload.kind)
    return to_jsonable(space)


@router.get("/spaces/{space_id}")
async def get_space(space_id: str, service: AppService = Depends(get_service)) -> dict:
    space = service.get_memory_space(space_id)
    if space is None:
        raise KeyError("记忆空间不存在")
    return to_jsonable(space)


@router.post("/spaces/{space_id}/archive")
async def archive_space(space_id: str, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    service.archive_memory_space(space_id)
    log.write("audit", "memory_space_archived", level="warn", space_id=space_id)
    return {"ok": True}


# ---- entries ------------------------------------------------------------
@router.get("/entries")
async def list_entries(
    space_id: str = Query(...),
    query: str | None = Query(default=None),
    kind: str | None = Query(default=None),
    include_deleted: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0, le=1_000_000),
    service: AppService = Depends(get_service),
) -> dict:
    rows = service.list_memory_entries(
        space_id, query=query, kind=kind, include_deleted=include_deleted, limit=limit, offset=offset,
    )
    return {"items": to_jsonable(rows), "total": len(rows)}


@router.get("/entries/{entry_id}")
async def read_entry(entry_id: str, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    entry = service.read_memory_entry(entry_id)
    if entry is None:
        raise KeyError("记忆条目不存在")
    log.write("audit", "memory_entry_read", space_id=entry.get("space_id"), entry_id=entry_id)
    return to_jsonable(entry)


@router.post("/entries")
async def upsert_entry(payload: MemoryEntryPayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    entry = await service.upsert_memory_entry(
        payload.space_id,
        payload.title,
        payload.content,
        kind=payload.kind,
        source=payload.source,
        contributed_session_id=payload.contributed_session_id,
        entry_id=payload.entry_id,
        actor_session_id=payload.actor_session_id,
    )
    log.write("audit", "memory_entry_written", space_id=payload.space_id, entry_id=entry.get("id"))
    return to_jsonable(entry)


@router.delete("/entries/{entry_id}")
async def delete_entry(
    entry_id: str,
    hard: bool = Query(default=False),
    service: AppService = Depends(get_service),
    log=Depends(get_log),
) -> dict:
    await service.delete_memory_entry(entry_id, hard=hard)
    log.write("audit", "memory_entry_deleted", level="warn", entry_id=entry_id, hard=hard)
    return {"ok": True}


@router.post("/entries/{entry_id}/restore")
async def restore_entry(entry_id: str, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    entry = await service.restore_memory_entry(entry_id)
    log.write("audit", "memory_entry_restored", entry_id=entry_id)
    return to_jsonable(entry)


@router.get("/search")
async def search(q: str = Query(..., max_length=200), space_kind: str | None = Query(default=None), service: AppService = Depends(get_service)) -> dict:
    return items(service.search_memory(q, space_kind=space_kind))


# ---- grants -------------------------------------------------------------
@router.get("/grants")
async def list_grants(
    session_id: str | None = Query(default=None),
    space_id: str | None = Query(default=None),
    include_revoked: bool = Query(default=False),
    service: AppService = Depends(get_service),
) -> dict:
    return items(service.list_memory_grants(session_id=session_id, space_id=space_id, include_revoked=include_revoked))


@router.post("/grants")
async def grant(payload: MemoryGrantPayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    record = service.grant_memory_access(
        payload.session_id,
        payload.space_id,
        payload.permission,
        payload.mode,
        ttl_seconds=payload.ttl_seconds,
        reason=payload.reason,
    )
    log.write(
        "audit", "memory_grant", level="warn", session_id=payload.session_id,
        space_id=payload.space_id, permission=payload.permission, mode=payload.mode,
    )
    return to_jsonable(record)


@router.delete("/grants/{grant_id}")
async def revoke_grant(grant_id: str, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    count = service.revoke_memory_access(grant_id=grant_id)
    log.write("audit", "memory_grant_revoked", level="warn", grant_id=grant_id, affected=count)
    return {"ok": True, "affected": count}


@router.post("/grants/prune")
async def prune_grants(service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    count = service.prune_expired_memory_grants()
    log.write("audit", "memory_grants_pruned", count=count)
    return {"ok": True, "affected": count}


# ---- audit --------------------------------------------------------------
@router.get("/audit")
async def audit_log(
    session_id: str | None = Query(default=None),
    space_id: str | None = Query(default=None),
    action: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0, le=1_000_000),
    service: AppService = Depends(get_service),
) -> dict:
    rows = service.list_memory_access_log(
        session_id=session_id, space_id=space_id, action=action, limit=limit, offset=offset,
    )
    return {"items": to_jsonable(rows), "total": len(rows)}


# ---- inheritance --------------------------------------------------------
@router.post("/spaces/{space_id}/inherit")
async def inherit(space_id: str, payload: MemoryInheritPayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    if payload.from_space != space_id:
        payload.from_space = payload.from_space or space_id
    result = await service.inherit_memory_entries(
        payload.from_space, payload.to_space, entry_ids=payload.entry_ids, mode=payload.mode,
    )
    log.write("audit", "memory_inherited", from_space=payload.from_space, to_space=payload.to_space)
    return to_jsonable(result)


# ---- workgroup members --------------------------------------------------
@router.get("/spaces/{space_id}/members")
async def list_members(space_id: str, service: AppService = Depends(get_service)) -> dict:
    return items(service.list_workgroup_members(space_id))


@router.post("/spaces/{space_id}/members")
async def add_member(space_id: str, payload: MemoryMemberPayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    service.add_workgroup_member(space_id, payload.session_id, payload.role)
    log.write("audit", "memory_member_added", space_id=space_id, session_id=payload.session_id)
    return {"ok": True}


@router.delete("/spaces/{space_id}/members/{session_id}")
async def remove_member(space_id: str, session_id: str, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    service.remove_workgroup_member(space_id, session_id)
    log.write("audit", "memory_member_removed", space_id=space_id, session_id=session_id)
    return {"ok": True}


# ---- settings -----------------------------------------------------------
@router.get("/settings")
async def memory_settings(service: AppService = Depends(get_service)) -> dict:
    return to_jsonable(service.memory_settings())


@router.patch("/settings")
async def update_memory_settings(payload: dict, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    service.update_memory_settings(**payload)
    log.write("audit", "memory_settings_updated", fields=sorted(payload))
    return to_jsonable(service.memory_settings())


# ---- archived session memories -----------------------------------------
@router.get("/archives")
async def list_archives(service: AppService = Depends(get_service)) -> dict:
    return items(service.deletions.archives())


@router.get("/archives/import-targets")
async def archive_import_targets(service: AppService = Depends(get_service)) -> dict:
    return items(service.deletions.archive_import_targets())


@router.post("/archives/{session_id}/import")
async def import_archive(
    session_id: str,
    payload: dict,
    service: AppService = Depends(get_service),
    log=Depends(get_log),
) -> dict:
    target_scope = (payload or {}).get("target_scope")
    if not target_scope:
        raise ValueError("请选择导入目标")
    await service.deletions.import_archive(session_id, target_scope)
    log.write("audit", "memory_archive_imported", session_id=session_id, target=target_scope)
    return {"ok": True}


@router.delete("/archives/{session_id}")
async def purge_archive(
    session_id: str,
    service: AppService = Depends(get_service),
    log=Depends(get_log),
) -> dict:
    service.deletions.purge_archive(session_id)
    log.write("audit", "memory_archive_purged", level="warn", session_id=session_id)
    return {"ok": True}


# ---- MEMORY.md files ----------------------------------------------------
@router.get("/files")
async def list_files(scope_prefix: str | None = Query(default=None), service: AppService = Depends(get_service)) -> dict:
    return items(await service.list_memory_records(scope_prefix))


@router.get("/files/{scope}")
async def read_file(scope: str, name: str = Query(default="MEMORY.md"), service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    content = await service.read_memory(scope, name)
    log.write("audit", "memory_file_read", scope=scope, name=name)
    return {"scope": scope, "name": name, "content": content}


@router.put("/files/{scope}")
async def write_file(scope: str, payload: MemoryFilePayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    await service.write_memory(scope, payload.content, payload.name)
    log.write("audit", "memory_file_written", scope=scope, name=payload.name)
    return {"ok": True}


@router.delete("/files/{scope}")
async def delete_file(scope: str, name: str = Query(default="MEMORY.md"), service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    removed = await service.delete_memory(scope, name)
    log.write("audit", "memory_file_deleted", level="warn", scope=scope, name=name)
    return {"ok": bool(removed)}


@router.get("/scopes")
async def memory_scopes(service: AppService = Depends(get_service)) -> dict:
    return {"items": [{"scope": scope, "label": label} for scope, label in service.memory_scope_choices()]}