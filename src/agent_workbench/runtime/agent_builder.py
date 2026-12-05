from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic_ai import Agent
from pydantic_ai.capabilities import WindowsWorkspace
from pydantic_ai_harness import FileSystem, SummarizingCompaction, TieredCompaction, ClearToolResults

from agent_workbench.config import DEFAULT_MAX_READ_CHARS
from agent_workbench.domain.entities import ModelConfig, Session
from agent_workbench.providers.factory import build_model, model_settings
from agent_workbench.tools.context import SessionDeps
from agent_workbench.tools.middleware import build_tool_hooks
from agent_workbench.tools.registry import default_registry, tool_allowed


def _read_tools() -> list[str]:
    return ["read_file", "list_files", "search_files"]


class _EffectiveSession:
    """只带"群组范围内生效"后的权限与工具策略的轻量会话视图。"""

    def __init__(self, session: Session, permissions: dict[str, bool], tool_policy: dict[str, Any]):
        self.id = session.id
        self.name = session.name
        self.workspace_path = session.workspace_path
        self.system_prompt = session.system_prompt
        self.adapter_type = session.adapter_type
        self.permissions = permissions
        self.tool_policy = tool_policy


def _effective_session(session: Session, deps: SessionDeps) -> _EffectiveSession:
    """群组范围内人工定义的工具执行能力（26）。

    权限可以"放大"会话权限——但只在群组内生效、不写回会话表，是临时授权；
    allow/deny 复用 tool_policy 白名单语义。离开群组后成员仍是原来的会话权限。
    """
    permissions = dict(session.permissions)
    tool_policy = dict(getattr(session, "tool_policy", None) or {})
    policy = getattr(deps, "group_tool_policy", None)
    if policy:
        for key, value in (policy.get("permissions") or {}).items():
            permissions[str(key)] = bool(value)
        tool_policy.setdefault("allow", []).extend(str(item) for item in (policy.get("allow") or []))
        tool_policy.setdefault("deny", []).extend(str(item) for item in (policy.get("deny") or []))
    return _EffectiveSession(session, permissions, tool_policy)


def build_agent(
    session: Session,
    model_config: ModelConfig,
    api_key: str,
    deps: SessionDeps,
) -> Agent[SessionDeps, str]:
    model = build_model(model_config, api_key)
    capabilities = []

    # 26：群组范围内人工定义的工具执行能力（可放大会话权限，仅群组内生效）。
    session = _effective_session(session, deps)
    workspace = Path(session.workspace_path).expanduser() if session.workspace_path else None
    if workspace is not None:
        capabilities.append(WindowsWorkspace(str(workspace)))
        file_tools = [name for name in _read_tools() if tool_allowed(session, name)]
        if file_tools:
            capabilities.append(
                FileSystem(
                    root_dir=str(workspace),
                    tools=file_tools,
                    max_read_chars=DEFAULT_MAX_READ_CHARS,
                    max_read_lines=2000,
                    max_list_results=500,
                    max_search_results=200,
                )
            )

    # Observation-only tool middleware rides the official Hooks capability, so
    # `read_file` keeps its name, schema, return text and permission checks.
    hooks = build_tool_hooks(deps)
    if hooks is not None:
        capabilities.append(hooks)

    # Reuse the official compaction stack: cheap tool-result clearing first,
    # then an LLM summary only when the history is still near the window.
    capabilities.append(
        TieredCompaction(
            tiers=[
                ClearToolResults(keep_pairs=3),
                SummarizingCompaction(keep_messages=12, preserve_first_user_message=True),
            ],
            target_fraction=0.75,
            context_window=max(8_000, int(model_config.context_limit)),
        )
    )

    # F1: the harness Memory capability is deliberately NOT mounted. Its
    # built-in read/search/write/delete tools are independent of the
    # `inject_memory` switch, so mounting it would let an unauthorized Agent
    # read or erase memory directly. Authorization-gated context reaches the
    # model only through `deps.memory_context` (service layer, policy-decided);
    # no memory tool is ever exposed to the Agent.

    # Tool assembly is registry-driven: each tool declares its permission,
    # side-effect nature, timeout and capability in one place. The registry
    # also applies the process-wide parallel cap, so no tool can bypass it.
    registry = default_registry()
    collaboration_mode = deps.collaboration.mode if deps.collaboration is not None else None
    specs = registry.for_session(
        session=session,
        workspace=workspace,
        collaboration_mode=collaboration_mode,
        group_mode=deps.group_verdict is not None,
    )
    tools = [registry.callable_for(spec.name) for spec in specs]

    permission_text = ", ".join(k for k, v in session.permissions.items() if v) or "无"
    workspace_text = str(workspace) if workspace else "（未设置工作目录，仅聊天）"
    no_workspace_note = ""
    if workspace is None and (session.permissions.get("write") or session.permissions.get("terminal")):
        no_workspace_note = (
            "\nFile tools are unavailable: the user must first choose a project folder; "
            "do not attempt file or command operations."
        )
    workspace_path_note = ""
    if workspace is not None:
        workspace_path_note = (
            "\nPath rules: file tools (read_file/list_files/search_files) only accept "
            "REAL paths inside the workspace root below. Pass either an absolute path "
            f"under it or a path relative to it: {workspace_text}. "
            "Windows device/UNC pseudo-paths (\\\\.\\nul, \\\\.\\, \\\\?\\, UNC shares) are "
            "invalid targets and will be rejected — never fabricate them; if unsure, use "
            "a relative path from the workspace root."
        )
    # P0-04 画布工具策略（系统级注入，无需每 Agent 单独配置）：
    # - 普通聊天绝不自动索引/开画布；
    # - 用户要看代码结构、调用关系、影响范围时优先画布工具（codegraph_index +
    #   canvas_open），不要逐个 read_file 轮询；
    # - codegraph_index 受理即返回 job_id（索引后台执行），随后 canvas_open 绑定该
    #   job 秒级返回 loading；不要循环轮询索引状态。
    # 缺陷 5 修复：Canvas Tool Policy 按实际授权工具动态注入——
    # 只有 registry 真正暴露的画布工具才写入策略；无画布工具时不注入。
    # 同时处理已有索引/过期索引/索引失败/正在执行的作业状态。
    authorized = {spec.name for spec in specs}
    canvas_tools = sorted(
        n for n in (
            "codegraph_index", "codegraph_search", "codegraph_relations",
            "canvas_open", "canvas_expand", "canvas_get",
        ) if n in authorized
    )
    canvas_policy = ""
    if canvas_tools:
        has_index = "codegraph_index" in canvas_tools
        has_open = "canvas_open" in canvas_tools
        canvas_policy = (
            "\nCanvas tool policy: for ordinary chat, do NOT run codegraph_index or open "
            "a canvas — answer directly. When the user asks to view code structure, call "
            "relations, or impact scope, use the canvas tools"
            + (f": call {has_index and 'codegraph_index' or 'canvas_open'} once "
               if has_index and has_open else ": call canvas_open")
            + " (it returns a job_id / loading canvas immediately while indexing runs "
              "in the background), then canvas_expand / codegraph_search / "
              "codegraph_relations for details. Index states: if a canvas shows "
              "'loading', the index is running in the background — do NOT poll; it "
              "auto-updates. If it shows 'stale', the workspace changed — call "
              "codegraph_index again (force). If it shows 'failed', the index "
              "failed — report the error, do not retry in a loop."
        )
    instructions = (
        "You are a session in AgentWorkbench, a Windows 11 desktop multi-session agent workbench.\n"
        f"Session: {session.name}. Workspace: {workspace_text}. Enabled permissions: {permission_text}.\n"
        "Use the provided tools for real work. Never claim a file operation, command, or message succeeded "
        "unless a tool result confirms it. If a tool is denied, explain the permission boundary instead of "
        "trying to bypass it. Keep answers concise unless the user asks for detail.\n"
    ) + no_workspace_note + workspace_path_note + canvas_policy
    if deps.collaboration is not None:
        c = deps.collaboration
        instructions += (
            f"\nYou are in a collaboration with session '{c.peer_name}' ({c.peer_session_id}). "
            "Use list_peers to see authorized targets, get_peer_status for a read-only status "
            "snapshot when you need to know whether a peer is running or finished, send_message "
            "to hand work to a peer, and finish_collaboration when the task is complete. "
            "Do not poll get_peer_status in a loop. Only those targets are authorized. "
            "Do not invent messages or claim a peer replied.\n"
        )
    if deps.group_verdict is not None:
        if deps.group_is_last_speaker:
            instructions += (
                "\n<group-verdict>\n"
                "你是本群组发言顺序的最后一位，负责最终验收。完成本轮工作后必须调用 "
                "report_verdict 提交结论：任务真正达标用 accepted=true；未达标用 "
                "accepted=false，并在 reason 里写清楚下一轮需要修复什么（会原样传回给"
                "第一位成员）。不要用普通文本代替这个工具调用。\n"
                "</group-verdict>\n"
            )
        else:
            instructions += (
                "\n<group-verdict>\n"
                "你不是末位成员，不要调用 report_verdict。完成后把本轮结果作为公开输出"
                "交给下一位成员即可。\n"
                "</group-verdict>\n"
            )
    if deps.memory_context.strip():        instructions += (
            "\n<project-and-shared-memory>\n"
            f"{deps.memory_context.strip()}\n"
            "</project-and-shared-memory>\n"
            "This block is durable project/task context from previous sessions. "
            "Use it as background; current tool results and user instructions take precedence.\n"
        )
    if session.system_prompt.strip():
        instructions += "\nSession-specific instructions:\n" + session.system_prompt.strip() + "\n"
    # 26：人工定义的成员分工（群组目标之外，本成员自己的职责/交付物）。
    if getattr(deps, "member_intent", "").strip():
        instructions += (
            "\n<member-intent>\n"
            "群组人工为你定义的职责/交付物（群组目标之外的分工）：\n"
            f"{deps.member_intent.strip()}\n"
            "这是你在本群组内的专属任务说明；与群组目标和当前消息冲突时，以当前消息为准。\n"
            "</member-intent>\n"
        )
    if deps.group_handoff == "message":
        # 放在会话自定义提示之后：message 是用户显式选择的产品模式，必须压住
        # 编码 Agent 常见的“先检查 workspace/git”惯性，避免闲聊被改造成验收任务。
        instructions += (
            "\n<group-chat-relay>\n"
            "这是持续群聊的会话式接力，不是工程任务、代码审查或验收流程。"
            "当前输入是用户消息或上一位成员的公开回复；请直接围绕其中的真实意图自然回应，"
            "并保持对话主题连续。除非当前消息明确要求读取代码、文件、Git 或工作区，"
            "否则不要调用相关工具，不要检查 workspace/git/index，不要因为群组目标为空而"
            "索要工程载体，也不要输出验收结论。不要调用或提及 report_verdict。"
            "后端会自动把你的公开回复交给下一位成员；不要声称已经手动投递或完成验收。\n"
            "</group-chat-relay>\n"
        )

    return Agent(
        model,
        deps_type=SessionDeps,
        capabilities=capabilities,
        tools=tools,
        instructions=instructions,
        model_settings=model_settings(model_config),
    )
