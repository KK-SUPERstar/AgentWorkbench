"""Model configuration endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from agent_workbench.api.deps import get_log, get_service
from agent_workbench.api.schemas import ModelPayload, ProbePayload
from agent_workbench.api.serializers import items, to_jsonable
from agent_workbench.application.service import AppService
from agent_workbench.domain.entities import ModelConfig

router = APIRouter(prefix="/models", tags=["models"])


def _to_config(payload: ModelPayload) -> ModelConfig:
    return ModelConfig(
        id=payload.id or "",
        display_name=payload.display_name,
        provider=payload.provider,
        base_url=payload.base_url,
        model_id=payload.model_id,
        context_limit=payload.context_limit,
        max_output=payload.max_output,
        timeout_s=payload.timeout_s,
        params=dict(payload.params or {}),
        capabilities=dict(payload.capabilities or {}),
        enabled=payload.enabled,
    )


@router.get("")
async def list_models(enabled_only: bool = Query(default=False), service: AppService = Depends(get_service)) -> dict:
    return items(service.list_models(enabled_only=enabled_only))


@router.get("/api")
async def list_api_models(enabled_only: bool = Query(default=True), service: AppService = Depends(get_service)) -> dict:
    return items(service.list_api_models(enabled_only=enabled_only))


@router.get("/{model_id}")
async def get_model(model_id: str, service: AppService = Depends(get_service)) -> dict:
    model = service.get_model(model_id)
    if model is None:
        raise KeyError("模型配置不存在")
    return to_jsonable(model)


@router.post("")
async def save_model(payload: ModelPayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    config = service.save_model(_to_config(payload), api_key=payload.api_key)
    log.write("audit", "model_saved", model_id=config.id, provider=config.provider, key_changed=bool(payload.api_key))
    return to_jsonable(config)


@router.put("/{model_id}")
async def update_model(model_id: str, payload: ModelPayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    payload.id = model_id
    existing = service.get_model(model_id)
    config = _to_config(payload)
    if existing is not None:
        # None / omitted => preserve stored JSON object; explicit {} => clear.
        if "params" not in payload.model_fields_set or payload.params is None:
            config.params = dict(existing.params or {})
        if "capabilities" not in payload.model_fields_set or payload.capabilities is None:
            config.capabilities = dict(existing.capabilities or {})
        if payload.api_key is None:
            config.credential_ref = existing.credential_ref
    config = service.save_model(config, api_key=payload.api_key)
    log.write("audit", "model_updated", model_id=config.id)
    return to_jsonable(config)


@router.delete("/{model_id}")
async def delete_model(model_id: str, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    try:
        service.delete_model(model_id)
    except Exception as exc:  # noqa: BLE001
        # 仍被会话/员工引用时必须 400/409，不能把 SQLite 外键错误漏成 500。
        if "FOREIGN KEY" in str(exc):
            raise ValueError("模型仍被会话或员工引用，请先解绑") from exc
        raise
    log.write("audit", "model_deleted", level="warn", model_id=model_id)
    return {"ok": True, "model_id": model_id}


@router.post("/probe")
async def probe_model(payload: ProbePayload, service: AppService = Depends(get_service), log=Depends(get_log)) -> dict:
    config = _to_config(payload.model)
    result = await service.probe_model(config, api_key=payload.api_key)
    log.write(
        "agent", "model_probe", level="info" if getattr(result, "ok", False) else "warn",
        model_id=config.model_id, ok=getattr(result, "ok", None),
    )
    return to_jsonable(result)


@router.post("/ensure/codex")
async def ensure_codex(service: AppService = Depends(get_service)) -> dict:
    return to_jsonable(service.ensure_codex_model())


@router.post("/ensure/web")
async def ensure_web(service: AppService = Depends(get_service)) -> dict:
    return to_jsonable(service.ensure_web_model())