from __future__ import annotations

from typing import Any

from agent_workbench.adapters.base import AdapterNotAvailable, AgentAdapter
from agent_workbench.adapters.codex_native import CodexNativeAdapter
from agent_workbench.adapters.pydantic_ai import PydanticAIAdapter
from agent_workbench.adapters.web_agent import WebAgentAdapter

# The four supported routes. Keep this list explicit: the GUI renders it and
# the runtime refuses anything not listed here, so a new backend cannot appear
# silently just because an import succeeded.
AGENT_ROUTES: list[dict[str, Any]] = [
    {
        "id": "pydantic_ai",
        "label": "API Agent",
        "description": "自有模型 + Pydantic AI 本地工具链，凭证在模型管理中配置。",
        "available": True,
    },
    {
        "id": "web_playwright",
        "label": "Web Agent",
        "description": "独立浏览器账号驱动真实网页聊天；模型在网页内，工具由本地按会话权限执行。",
        "available": True,
    },
    {
        "id": "codex",
        "label": "Native Agent（Codex App Server）",
        "description": "官方 codex app-server，ChatGPT 账号授权，自带 shell/patch/MCP 工具。",
        "available": True,
    },
    {
        "id": "a2a",
        "label": "A2A Agent",
        "description": "跨进程/跨机器 Agent 协议接入（预留，不在本次范围）。",
        "available": False,
    },
]


def route_info(adapter_type: str) -> dict[str, Any] | None:
    for route in AGENT_ROUTES:
        if route["id"] == adapter_type:
            return route
    return None


def create_adapter(adapter_type: str, **kwargs) -> AgentAdapter:
    if adapter_type in ("pydantic_ai", "api", ""):
        return PydanticAIAdapter(**kwargs)
    if adapter_type == "codex":
        return CodexNativeAdapter(**kwargs)
    if adapter_type == "web_playwright":
        session = kwargs.get("session")
        if session is None:
            raise AdapterNotAvailable("Web Agent 需要会话上下文（session）")
        return WebAgentAdapter(**kwargs)
    if adapter_type == "a2a":
        raise AdapterNotAvailable("A2A Agent 尚未接入：本次只保留路线，不实现协议栈")
    raise AdapterNotAvailable(f"未知 Agent 适配器：{adapter_type}")
