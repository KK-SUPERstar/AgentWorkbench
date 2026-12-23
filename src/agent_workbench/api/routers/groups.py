"""Multi-Agent group session endpoints.

Groups sit on top of the collaboration runtime: creation provisions a relay
collaboration + Task, relay advancement is deterministic round-robin, user
messages are delivered to the next speaker or to @-mentioned members.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from agent_workbench.api.deps import get_log, get_service
from agent_workbench.api.schemas import (
    GroupCreatePayload,
    GroupMemberIntentsPayload,
    GroupMemberPayload,
    GroupMemberPolicyPayload,
    GroupMessagePayload,
    GroupReorderPayload,
    GroupUpdatePayload,
    GroupWorkspacePayload,
    StructuredMemberIntent,
)
from agent_workbench.application.service import AppService

router = APIRouter(tags=["groups"])


@router.get("/groups")
async def list_groups(status: str | None = Query(default=None), service: AppService = Depends(get_service)) -> dict:
    groups = service.list_groups(status=status)
    return {
        "items": [
            {**group.snapshot(), "members": service.repo.groups.members(group.id)}
            for group in groups
        ]
    }


@router.post("/groups")
async def create_group(payload: GroupCreatePayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    if payload.member_agent_ids:
        # V3 主路径：成员=员工，每成员获得群组会话专属执行上下文。
        result = await service.runtime.create_group_v3(
            name=payload.name,
            objective=payload.objective,
            member_agent_ids=payload.member_agent_ids,
            roles=payload.roles,
            workspace_path=payload.workspace_path,
            max_rounds=payload.max_rounds,
            retry_limit=payload.retry_limit,
            handoff=payload.handoff,
            budget=payload.budget,
        )
        log.write("agent", "group_created", group_id=result["group"].id,
                 member_agent_ids=payload.member_agent_ids, handoff=payload.handoff)
        return result
    if not payload.member_session_ids:
        raise ValueError("必须提供 member_agent_ids（V3）或 member_session_ids（legacy）")
    group = await service.create_group(
        name=payload.name,
        objective=payload.objective,
        member_session_ids=payload.member_session_ids,
        roles=payload.roles,
        workspace_path=payload.workspace_path,
        max_rounds=payload.max_rounds,
        retry_limit=payload.retry_limit,
        handoff=payload.handoff,
        budget=payload.budget,
    )
    log.write("agent", "group_created", group_id=group.id, members=payload.member_session_ids,
              handoff=payload.handoff)
    return service.group_detail(group.id)


@router.get("/groups/{group_id}")
async def group_detail(group_id: str, service: AppService = Depends(get_service)) -> dict:
    detail = service.group_detail(group_id)
    if detail is None:
        raise KeyError("群组不存在")
    return detail


@router.patch("/groups/{group_id}")
async def update_group(group_id: str, payload: GroupUpdatePayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    group = service.update_group(
        group_id,
        name=payload.name,
        objective=payload.objective,
        speak_policy=payload.speak_policy,
        max_rounds=payload.max_rounds,
        retry_limit=payload.retry_limit,
        auto_relay=payload.auto_relay,
    )
    if payload.routes is not None:
        service.set_group_routes(
            group_id,
            [route.model_dump() for route in payload.routes],
        )
    log.write("agent", "group_updated", group_id=group_id)
    return service.group_detail(group_id)


@router.post("/groups/{group_id}/archive")
async def archive_group(group_id: str, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    service.archive_group(group_id)
    log.write("agent", "group_archived", group_id=group_id)
    return {"ok": True}


@router.delete("/groups/{group_id}")
async def delete_group(group_id: str, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    service.delete_group(group_id)
    log.write("agent", "group_deleted", group_id=group_id)
    return {"ok": True}


@router.post("/groups/{group_id}/members")
async def add_member(group_id: str, payload: GroupMemberPayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    service.add_member(group_id, payload.session_id, payload.group_role, agent_id=payload.agent_id)
    log.write("agent", "group_member_added", group_id=group_id, session_id=payload.session_id)
    return service.group_detail(group_id)


@router.patch("/groups/{group_id}/members/{session_id}/policy")
async def set_member_policy(
    group_id: str,
    session_id: str,
    payload: GroupMemberPolicyPayload,
    service: AppService = Depends(get_service),
    log=Depends(get_log),
) -> dict:
    """26：群组范围内人工定义某成员的工具执行能力（可放大、仅群组内生效）。"""
    result = service.set_member_policy(
        group_id, session_id,
        permissions=payload.permissions, allow=payload.allow,
        deny=payload.deny, stage_roles=payload.stage_roles,
        expires_at=payload.expires_at,
    )
    log.write(
        "agent", "group_member_policy_updated", group_id=group_id,
        session_id=session_id, permissions=payload.permissions,
        allow=payload.allow, deny=payload.deny,
    )
    return result


@router.put("/groups/{group_id}/member-intents")
async def set_member_intents(
    group_id: str,
    payload: GroupMemberIntentsPayload,
    service: AppService = Depends(get_service),
    log=Depends(get_log),
) -> dict:
    """26：群组人工定义的成员分工（群组目标之外，每成员各自的职责/交付物）。

    结构化意图：值可以是 legacy 字符串或 {role, goal, scope, done_criteria,
    handoff_rule} 对象；返回归一化后的 member_intents。
    """
    intents = {
        sid: (value.model_dump() if isinstance(value, StructuredMemberIntent) else value)
        for sid, value in payload.intents.items()
    }
    result = service.set_member_intents(group_id, intents)
    log.write("agent", "group_member_intents_updated", group_id=group_id, count=len(result))
    return {"group_id": group_id, "member_intents": result}


@router.delete("/groups/{group_id}/members/{session_id}")
async def remove_member(group_id: str, session_id: str, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    service.remove_member(group_id, session_id)
    log.write("agent", "group_member_removed", group_id=group_id, session_id=session_id)
    return {"ok": True}


@router.post("/groups/{group_id}/speak-order")
async def reorder_speakers(group_id: str, payload: GroupReorderPayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    service.reorder_members(group_id, payload.ordered_session_ids)
    log.write("agent", "group_reordered", group_id=group_id)
    return service.group_detail(group_id)


@router.post("/groups/{group_id}/workspace")
async def set_workspace(group_id: str, payload: GroupWorkspacePayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    group = service.set_group_workspace(
        group_id, payload.workspace_path,
        repo_root=payload.repo_root, repo_required=payload.repo_required,
    )
    log.write("agent", "group_workspace_changed", group_id=group_id, workspace=payload.workspace_path)
    return service.group_detail(group_id)


@router.get("/groups/{group_id}/messages")
async def group_messages(
    group_id: str,
    limit: int = Query(default=500, ge=1, le=5000),
    service: AppService = Depends(get_service),
) -> dict:
    rows = service.group_messages(group_id, limit=limit)
    return {"items": rows, "total": len(rows)}


@router.post("/groups/{group_id}/messages")
async def send_group_message(group_id: str, payload: GroupMessagePayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    if not payload.text.strip():
        raise ValueError("消息不能为空")
    result = await service.send_group_message(
        group_id,
        payload.sender_session_id,
        payload.text,
        payload.mention_session_ids,
        payload.client_message_id,
        payload.mode,
    )
    log.write("agent", "group_message_sent", group_id=group_id, sender=payload.sender_session_id,
              mentions=payload.mention_session_ids)
    return result


@router.post("/groups/{group_id}/start")
async def start_group(group_id: str, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    result = await service.start_group(group_id)
    log.write("agent", "group_started", group_id=group_id)
    return result


@router.post("/groups/{group_id}/pause")
async def pause_group(group_id: str, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    service.pause_group(group_id)
    log.write("agent", "group_paused", group_id=group_id)
    return {"ok": True}


@router.post("/groups/{group_id}/resume")
async def resume_group(group_id: str, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    await service.resume_group(group_id)
    log.write("agent", "group_resumed", group_id=group_id)
    return {"ok": True}


@router.post("/groups/{group_id}/stop")
async def stop_group(group_id: str, reason: str = Query(default="用户停止群组"), service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    service.stop_group(group_id, reason)
    log.write("agent", "group_stopped", group_id=group_id, reason=reason)
    return {"ok": True}


@router.get("/groups/{group_id}/progress")
async def group_progress(group_id: str, service: AppService = Depends(get_service)) -> dict:
    detail = service.group_detail(group_id)
    if detail is None:
        raise KeyError("群组不存在")
    return detail["progress"]
