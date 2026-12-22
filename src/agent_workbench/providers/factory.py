from __future__ import annotations

from typing import Any

import httpx2
from pydantic_ai._http import create_async_httpx2_client
from pydantic_ai.models import Model
from pydantic_ai.settings import ModelSettings

from agent_workbench.domain.entities import ModelConfig
from agent_workbench.providers.specs import ProviderSpec, spec_for


class ProviderConfigError(ValueError):
    pass


def _timeout_param(params: dict[str, Any], key: str, default: float) -> float:
    raw = params.get(key, default)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def build_http_client(config: ModelConfig) -> httpx2.AsyncClient:
    """Build an HTTP client with connect/read/write/pool timeouts separated.

    Defaults: connect 10s, read ``config.timeout_s``, write 30s, pool 10s.
    Each can be overridden via ``config.params``:
    ``connect_timeout_s`` / ``read_timeout_s`` / ``write_timeout_s`` /
    ``pool_timeout_s``. No entity field or migration is added; params carry it.

    Pydantic AI 0.77's OpenAI/Anthropic providers accept an ``httpx2.AsyncClient``
    (the vendored httpx2 2.16.2 shipped with pydantic-ai-slim); the legacy
    ``httpx.AsyncClient`` is deprecated on the OpenAI side and rejected outright
    by the Anthropic SDK, so the client is built through
    ``create_async_httpx2_client`` with a phase-separated ``httpx2.Timeout``.
    """
    params: dict[str, Any] = dict(config.params or {})
    timeout = httpx2.Timeout(
        connect=_timeout_param(params, "connect_timeout_s", 10.0),
        read=_timeout_param(params, "read_timeout_s", config.timeout_s),
        write=_timeout_param(params, "write_timeout_s", 30.0),
        pool=_timeout_param(params, "pool_timeout_s", 10.0),
    )
    return create_async_httpx2_client(timeout=timeout)


def _thinking_profile(config: ModelConfig, spec: ProviderSpec) -> dict[str, Any] | None:
    """Return an OpenAI-compatible profile override for capability-marked models.

    Only ``openai`` / ``openai_compatible`` providers use the OpenAI
    ``reasoning_effort`` mapping. Anthropic (and any future non-OpenAI kind)
    keeps its own provider profile and is never given OpenAI profile keys.

    Pydantic AI merges a partial profile dict on top of its provider/profile
    defaults (``Model.profile`` uses ``merge_profile``), so returning only
    ``supports_thinking`` preserves known-model fields such as
    ``context_window`` and ``openai_supports_reasoning``.
    """
    if spec.kind not in {"openai", "openai_compatible"}:
        return None
    capabilities = config.capabilities if isinstance(config.capabilities, dict) else {}
    if capabilities.get("supports_thinking") is True:
        return {"supports_thinking": True}
    return None


def build_model(config: ModelConfig, api_key: str | None) -> Model:
    if not api_key:
        raise ProviderConfigError("该模型没有可用 API Key，请先在模型管理中配置")
    spec = spec_for(config.provider)
    base_url = (config.base_url or spec.default_base_url).strip()
    model_id = (config.model_id or spec.default_model).strip()
    if not model_id:
        raise ProviderConfigError("model_id 不能为空")
    if not base_url and spec.kind != "anthropic":
        raise ProviderConfigError("base_url 不能为空")

    http_client = build_http_client(config)

    if spec.kind == "anthropic":
        # Provider SDKs are heavy (Anthropic alone pulls ~8s of type modules).
        # Import only the selected provider when a model is actually built, so
        # the GUI can show its window before any model session starts.
        from pydantic_ai.models.anthropic import AnthropicModel
        from pydantic_ai.providers.anthropic import AnthropicProvider

        provider = AnthropicProvider(
            api_key=api_key,
            base_url=base_url or None,
            http_client=http_client,
        )
        return AnthropicModel(model_id, provider=provider)

    from pydantic_ai.models.openai import OpenAIChatModel
    from pydantic_ai.providers.openai import OpenAIProvider

    provider = OpenAIProvider(
        base_url=base_url,
        api_key=api_key,
        http_client=http_client,
    )
    return OpenAIChatModel(
        model_id, provider=provider, profile=_thinking_profile(config, spec)
    )


def model_settings(config: ModelConfig, *, thinking: str | None = None) -> ModelSettings:
    """Build Pydantic AI model settings.

    ``thinking`` is the group member's resolved effective level (``off`` /
    ``high``); when provided it overrides the model-level default in
    ``config.params["thinking"]``. Group members always pass an explicit
    value so their checkbox is authoritative; non-group sessions keep the
    model default by passing ``None``.
    """
    params: dict[str, Any] = dict(config.params or {})
    settings: dict[str, Any] = {}
    for key in ("temperature", "top_p", "top_k", "max_tokens", "seed", "parallel_tool_calls"):
        if key in params and params[key] is not None:
            settings[key] = params[key]
    if thinking == "high":
        settings["thinking"] = "high"
    elif thinking == "off":
        settings["thinking"] = False
    elif "thinking" in params and params["thinking"]:
        settings["thinking"] = params["thinking"]
    if "extra_body" in params and isinstance(params["extra_body"], dict):
        settings["extra_body"] = params["extra_body"]
    settings.setdefault("max_tokens", config.max_output)
    settings.setdefault("timeout", config.timeout_s)
    # SDK-internal retries are disabled on purpose: the runtime retry runner
    # (policy + limiter + side-effect guard) owns every automatic retry, so a
    # second hidden retry layer would replay uncertain operations twice.
    settings.setdefault("max_retries", 0)
    return ModelSettings(**settings)
