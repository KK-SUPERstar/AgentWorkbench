"""Model domain: model configs (R2.2 batch 1)."""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import urlsplit

from agent_workbench.application.service_base import ServiceBase
from agent_workbench.domain.entities import ModelConfig
from agent_workbench.providers.probe import ProbeResult
from agent_workbench.utils.ids import new_id

ROUTE_PLACEHOLDER_PROVIDERS = frozenset({"codex", "web"})
CODEX_MODEL_ID = "codex-app-server"
WEB_MODEL_ID = "web-browser"


class ModelService(ServiceBase):
    """Owns model configuration rows and their credentials."""

    domain = "model"
    ROUTE_PLACEHOLDER_PROVIDERS = ROUTE_PLACEHOLDER_PROVIDERS
    CODEX_MODEL_ID = CODEX_MODEL_ID
    WEB_MODEL_ID = WEB_MODEL_ID

    def __init__(self, *, repo: Any, credentials: Any | None = None,
                 runtime: Any | None = None, event_bus: Any | None = None) -> None:
        super().__init__(repo=repo, runtime=runtime, event_bus=event_bus)
        self.credentials = credentials

    def list_models(self, *, enabled_only: bool = False) -> list[ModelConfig]:
        return self.repo.models.list(enabled_only=enabled_only)

    def is_route_placeholder(self, model: ModelConfig | None) -> bool:
        if model is None:
            return False
        if model.provider in self.ROUTE_PLACEHOLDER_PROVIDERS:
            return True
        if str(model.id) in (self.CODEX_MODEL_ID, self.WEB_MODEL_ID):
            return True
        return str((model.capabilities or {}).get("route") or "") in {"native", "web"}

    def list_api_models(self, *, enabled_only: bool = True) -> list[ModelConfig]:
        return [m for m in self.list_models(enabled_only=enabled_only)
                if not self.is_route_placeholder(m)]

    def get_model(self, model_id: str) -> ModelConfig | None:
        return self.repo.models.get(model_id)

    def validate_model_config(self, config: ModelConfig) -> None:
        """D-08：保存前做语义校验（REST 与 Qt 共用同一套规则）。

        路由占位模型（codex / web）不访问 API，允许空 base_url；其余模型
        必须同时具备非空 model_id 与合法的 http(s) base_url，避免「保存成功
        但运行时才发现请求地址为空」的配置错误。
        """
        provider = str(config.provider or "").strip().lower()
        config.provider = provider or "openai-compatible"
        if self.is_route_placeholder(config):
            return
        strict = os.environ.get("AGENT_WORKBENCH_MODEL_CONFIG_STRICT", "1").strip().lower() not in (
            "0", "false", "no", "off",
        )
        if not strict:
            # 产品复核前的回退路径：只做去空白规范化，不因空 model_id/base_url 拒绝保存。
            config.model_id = str(config.model_id or "").strip()
            config.base_url = str(config.base_url or "").strip()
            return
        model_id = str(config.model_id or "").strip()
        if not model_id:
            raise ValueError("模型 ID 不能为空：请填写供应商侧的模型名称（如 deepseek-chat）")
        config.model_id = model_id
        base_url = str(config.base_url or "").strip()
        if not base_url:
            raise ValueError("Base URL 不能为空：请填写 http(s):// 开头的 API 地址")
        parsed = urlsplit(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("Base URL 必须是 http:// 或 https:// 开头的完整地址")
        config.base_url = base_url

    def save_model(self, config: ModelConfig, api_key: str | None = None) -> ModelConfig:
        self.validate_model_config(config)
        if config.id is None or not config.id:
            config.id = new_id("model")
        existing = self.repo.models.get(config.id)
        if api_key:
            # Reuse the existing credential slot on edit so old secrets do not
            # become orphaned; only allocate a new ref for a new model/key.
            secret_id = (
                config.credential_ref
                or (existing.credential_ref if existing is not None else None)
                or new_id("cred")
            )
            self.credentials.save(secret_id, api_key)
            config.credential_ref = secret_id
        elif existing is not None and not config.credential_ref:
            # Editing other fields without re-entering the API key must keep
            # the stored credential reference.
            config.credential_ref = existing.credential_ref
        if existing is None:
            return self.repo.models.create(config)
        return self.repo.models.update(config)

    def delete_model(self, model_id: str) -> None:
        config = self.repo.models.get(model_id)
        if config is None:
            return
        self.repo.models.delete(model_id)
        self.credentials.delete(config.credential_ref)

    async def probe_model(self, config: ModelConfig, api_key: str | None = None) -> ProbeResult:
        from agent_workbench.providers.probe import probe_model

        key = api_key or self.credentials.load(config.credential_ref)
        result = await probe_model(config, key)
        if result.ok:
            merged = dict(config.capabilities or {})
            merged.update(result.capabilities)
            config.capabilities = merged
            if self.repo.models.get(config.id):
                self.repo.models.update(config)
        return result

    def ensure_codex_model(self) -> ModelConfig:
        existing = self.repo.models.get(self.CODEX_MODEL_ID)
        if existing is not None:
            return existing
        config = ModelConfig(
            id=self.CODEX_MODEL_ID,
            display_name="Codex（ChatGPT 账号）",
            provider="codex",
            base_url="",
            model_id="codex",
            credential_ref=None,
            context_limit=0,
            max_output=0,
            timeout_s=3600.0,
            capabilities={"route": "native", "owned_by": "codex-app-server"},
        )
        self.repo.models.create(config)
        return config

    def ensure_web_model(self) -> ModelConfig:
        existing = self.repo.models.get(self.WEB_MODEL_ID)
        if existing is not None:
            return existing
        config = ModelConfig(
            id=self.WEB_MODEL_ID,
            display_name="Web（浏览器账号）",
            provider="web",
            base_url="",
            model_id="web-session",
            credential_ref=None,
            context_limit=0,
            max_output=0,
            timeout_s=600.0,
            capabilities={"route": "web", "owned_by": "browser-profile"},
        )
        self.repo.models.create(config)
        return config
