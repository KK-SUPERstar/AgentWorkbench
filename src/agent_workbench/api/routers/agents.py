"""Agent profile endpoints (reusable configuration, never runtime)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from agent_workbench.api.deps import get_log, get_service
from agent_workbench.api.schemas import AgentPatch, AgentPayload
from agent_workbench.api.serializers import items, to_jsonable
from agent_workbench.application.service import AppService

router = APIRouter(prefix="/agents", tags=["agents"])


@router.get("")
async def list_agents(
    include_archived: bool = Query(default=False),
    search: str = Query(default=""),
    service: AppService = Depends(get_service),
) -> dict:
    return items(service.list_agents(include_archived=include_archived, search=search))


@router.get("/{agent_id}")
async def get_agent(agent_id: str, service: AppService = Depends(get_service)) -> dict:
    agent = service.get_agent(agent_id)
    if agent is None:
        raise KeyError("Agent 不存在")
    return to_jsonable(agent)


@router.post("")
async def create_agent(payload: AgentPayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    agent = service.create_agent(
        name=payload.name,
        model_config_id=payload.model_config_id,
        role=payload.role,
        description=payload.description,
        system_prompt=payload.system_prompt,
        tool_policy=payload.tool_policy,
        permissions=payload.permissions,
        default_workspace=payload.default_workspace,
        adapter_type=payload.adapter_type,
        memory_scope=payload.memory_scope,
        execution_mode=payload.execution_mode,
        reviewer_slot=payload.reviewer_slot,
    )
    log.write("audit", "agent_created", agent_id=agent.id, adapter_type=agent.adapter_type)
    return to_jsonable(agent)


@router.patch("/{agent_id}")
async def update_agent(agent_id: str, patch: AgentPatch, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    current = service.get_agent(agent_id)
    if current is None:
        raise KeyError("Agent 不存在")
    data = patch.model_dump(exclude_unset=True)
    for key, value in data.items():
        if key in ("permissions", "tool_policy") and value is not None:
            setattr(current, key, dict(value))
        elif value is not None:
            setattr(current, key, value)
    agent = service.update_agent(current)
    log.write("audit", "agent_updated", agent_id=agent.id, fields=sorted(data))
    return to_jsonable(agent)


@router.post("/{agent_id}/archive")
async def archive_agent(agent_id: str, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    service.archive_agent(agent_id)
    log.write("audit", "agent_archived", agent_id=agent_id)
    return {"ok": True}


@router.post("/{agent_id}/unarchive")
async def unarchive_agent(agent_id: str, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    service.unarchive_agent(agent_id)
    log.write("audit", "agent_unarchived", agent_id=agent_id)
    return {"ok": True}


@router.delete("/{agent_id}")
async def delete_agent(agent_id: str, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    service.delete_agent(agent_id)
    log.write("audit", "agent_deleted", level="warn", agent_id=agent_id)
    return {"ok": True}