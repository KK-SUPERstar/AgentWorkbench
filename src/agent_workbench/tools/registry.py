"""Single registry for Agent-facing tools.

Before this module existed, ``runtime/agent_builder.py`` appended tool
functions by hand and encoded each tool's permission gate inline. That made
it impossible to answer "which tools exist, what do they cost, which
permission do they need" without reading the builder. The registry keeps one
declarative record per tool and lets the builder assemble from it.

The registry is intentionally small: it does not replace pydantic-ai's tool
schema generation, and it does not own execution. It records metadata, applies
a uniform timeout / concurrency guard, and answers capability queries.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from agent_workbench.config import (
    DEFAULT_MAX_PARALLEL_TOOLS,
    DEFAULT_MAX_TOOL_RESULT_CHARS,
    DEFAULT_TOOL_TIMEOUT,
)
from agent_workbench.runtime.metrics import InstrumentedSemaphore, RuntimeMetrics, semaphore_summary
from agent_workbench.tools.truncation import cap_tool_output

# A single process-wide cap. Tool calls from different sessions compete for it,
# which is the point: without it, N sessions x M parallel tools can saturate the
# disk and SQLite writer at once.
_TOOL_METRICS = RuntimeMetrics()
_TOOL_SEMAPHORE = InstrumentedSemaphore(max(1, DEFAULT_MAX_PARALLEL_TOOLS), _TOOL_METRICS, "tool")


def tool_metrics_snapshot() -> dict[str, Any]:
    """进程级工具并发与输出截断指标（供 /system/metrics 汇总）。"""
    return {
        "semaphore": semaphore_summary(_TOOL_METRICS, "tool"),
        "output": {
            "capped_total": int(_TOOL_METRICS.counters.get("tool_output.capped_total", 0)),
            "max_result_chars": DEFAULT_MAX_TOOL_RESULT_CHARS,
        },
    }


@dataclass(frozen=True)
class ToolSpec:
    """Everything the system needs to know about one Agent-facing tool."""

    name: str
    func: Callable[..., Any]
    permission: str | None = None
    side_effect: bool = False
    cacheable: bool = False
    timeout_s: float | None = None
    parallel_safe: bool = True
    requires_collaboration: bool = False
    requires_group: bool = False
    requires_planning: bool = False
    verifier_only: bool = False
    reviewer_gate_only: bool = False
    completion_verifier_only: bool = False
    capability: str = "workspace"
    summary: str = ""
    source: str = "local"
    executable: bool = True
    boundary: str = ""

    @property
    def description(self) -> str:
        return self.summary or (inspect.getdoc(self.func) or "").splitlines()[0]

    def build_callable(self) -> Callable[..., Any]:
        """Return the callable pydantic-ai should receive.

        The wrapper applies the process-wide concurrency cap, when the spec
        declares one a hard timeout, and the P0-1 hard cap on tool output size
        (truncated text carries a marker). ``functools.wraps`` preserves the
        name, docstring and signature so pydantic-ai still derives the schema.
        """
        func = self.func
        timeout_s = self.timeout_s
        semaphore = _TOOL_SEMAPHORE if self.parallel_safe else None

        def _note_capped() -> None:
            _TOOL_METRICS.inc("tool_output.capped_total")

        if not inspect.iscoroutinefunction(func):
            @functools.wraps(func)
            def guarded_sync(*args: Any, **kwargs: Any) -> Any:
                return cap_tool_output(func(*args, **kwargs), on_truncate=_note_capped)

            return guarded_sync

        async def _invoke(*args: Any, **kwargs: Any) -> Any:
            if timeout_s is None:
                return await func(*args, **kwargs)
            return await asyncio.wait_for(func(*args, **kwargs), timeout=timeout_s)

        @functools.wraps(func)
        async def guarded(*args: Any, **kwargs: Any) -> Any:
            if semaphore is None:
                result = await _invoke(*args, **kwargs)
            else:
                async with semaphore:
                    result = await _invoke(*args, **kwargs)
            return cap_tool_output(result, on_truncate=_note_capped)

        return guarded


@dataclass(frozen=True)
class ToolSource:
    """A non-local tool source registered for capability discovery.

    Registering a source is not the same as exposing tools: ``executable`` and
    ``boundary`` must state what the runtime can actually do. In particular an
    unavailable source is recorded so the UI can show "unsupported" instead of
    inventing a switch that does nothing.
    """

    name: str
    kind: str
    executable: bool
    transport: str = ""
    tools: tuple[str, ...] = ()
    boundary: str = ""
    note: str = ""


class ToolRegistry:
    def __init__(self) -> None:
        self._specs: dict[str, ToolSpec] = {}
        self._wrapped: dict[str, Callable[..., Any]] = {}
        self._sources: dict[str, ToolSource] = {}

    def register(self, spec: ToolSpec) -> ToolSpec:
        if spec.name in self._specs:
            raise ValueError(f"duplicate tool name: {spec.name}")
        self._specs[spec.name] = spec
        self._wrapped[spec.name] = spec.build_callable()
        return spec

    def register_source(self, source: ToolSource) -> ToolSource:
        if source.name in self._sources:
            raise ValueError(f"duplicate tool source: {source.name}")
        self._sources[source.name] = source
        return source

    def sources(self) -> list[ToolSource]:
        return list(self._sources.values())

    def get(self, name: str) -> ToolSpec:
        return self._specs[name]

    def all(self) -> list[ToolSpec]:
        return list(self._specs.values())

    def names(self) -> list[str]:
        return list(self._specs)

    def callable_for(self, name: str) -> Callable[..., Any]:
        return self._wrapped[name]

    def for_session(
        self,
        *,
        session: Any,
        workspace: Path | None,
        collaboration_mode: str | None,
        group_mode: bool = False,
        planning_mode: bool = False,
        verifier_mode: bool = False,
        reviewer_gate_mode: bool = False,
        completion_verifier_mode: bool = False,
        audit_only: bool = False,
    ) -> list[ToolSpec]:
        """Resolve the specs a session may use, mirroring the old inline gates."""
        from agent_workbench.runtime.verification import (
            COMPLETION_VERIFIER_TOOLS,
            READONLY_AUDIT_TOOLS,
            REVIEWER_GATE_TOOLS,
            VERIFIER_TOOLS,
        )

        bound_gate_mode = verifier_mode or reviewer_gate_mode or completion_verifier_mode
        selected: list[ToolSpec] = []
        for spec in self._specs.values():
            if not spec.executable:
                continue
            if spec.verifier_only and not verifier_mode:
                continue
            if spec.reviewer_gate_only and not reviewer_gate_mode:
                continue
            if spec.completion_verifier_only and not completion_verifier_mode:
                continue
            if verifier_mode and spec.name not in VERIFIER_TOOLS:
                continue
            if reviewer_gate_mode and spec.name not in REVIEWER_GATE_TOOLS:
                continue
            if completion_verifier_mode and spec.name not in COMPLETION_VERIFIER_TOOLS:
                continue
            if audit_only and not bound_gate_mode and spec.name not in READONLY_AUDIT_TOOLS:
                continue
            if spec.requires_group and not group_mode:
                continue
            if spec.requires_planning and not planning_mode:
                continue
            if spec.requires_collaboration and collaboration_mode != "active":
                continue
            if spec.permission is not None:
                if workspace is None:
                    continue
                verifier_whitelisted = (bound_gate_mode or audit_only) and spec.name == "run_verification"
                if not verifier_whitelisted and not session.permissions.get(spec.permission, False):
                    continue
            if not tool_allowed(session, spec.name):
                continue
            selected.append(spec)
        return selected

    def describe(self) -> list[dict[str, Any]]:
        return [
            {
                "name": spec.name,
                "summary": spec.description,
                "permission": spec.permission,
                "side_effect": spec.side_effect,
                "cacheable": spec.cacheable,
                "timeout_s": spec.timeout_s,
                "parallel_safe": spec.parallel_safe,
                "capability": spec.capability,
                "source": spec.source,
                "executable": spec.executable,
                "boundary": spec.boundary,
            }
            for spec in self._specs.values()
        ]


def tool_allowed(session: Any, name: str) -> bool:
    """Honour the session-level allow/deny list.

    Kept as a module function because both the builder (for capability-provided
    file tools) and the registry need the identical rule.
    """
    policy = getattr(session, "tool_policy", None) or {}
    allowed = {str(item) for item in (policy.get("allow") or [])}
    denied = {str(item) for item in (policy.get("deny") or [])}
    if name in denied:
        return False
    return not allowed or name in allowed


def register_all(registry: ToolRegistry, specs: Iterable[ToolSpec]) -> ToolRegistry:
    for spec in specs:
        registry.register(spec)
    return registry


def build_default_registry() -> ToolRegistry:
    """The production registry.

    Imports are local so that importing this module never pulls in the whole
    tool stack (the same reason ``agent_builder`` imports lazily elsewhere).
    """
    from agent_workbench.tools import file_tools
    from agent_workbench.tools.collaboration_tools import (
        finish_collaboration,
        get_peer_status,
        list_peers,
        send_message,
    )
    from agent_workbench.tools.git_tools import git_diff
    from agent_workbench.tools.group_tools import (
        report_done_criteria,
        report_intent,
        report_verdict,
    )
    from agent_workbench.tools.meta_tools import (
        ask_user,
        budget_self_check,
        report_completion_review,
        report_review,
        report_verification,
        run_verification,
    )
    from agent_workbench.tools.permission_tools import request_permission
    from agent_workbench.tools.task_planning_tools import (
        create_task_plan,
        decide_stage_review,
        decide_task_baseline,
        propose_plan_update,
        request_stage_review,
        submit_stage_artifact,
    )
    from agent_workbench.tools.workspace_tools import (
        apply_patch,
        git_status,
        run_command,
        write_file,
    )

    registry = ToolRegistry()
    from agent_workbench.tools.canvas_tools import (
        canvas_expand,
        canvas_get,
        canvas_highlight,
        canvas_open,
        canvas_patch,
        codegraph_index,
        codegraph_relations,
        codegraph_search,
        codegraph_status,
    )

    register_all(registry, [
        ToolSpec(
            name="git_status", func=git_status, permission="read",
            capability="workspace",
            summary="Show git status for the session workspace.",
        ),
        ToolSpec(
            name="run_command", func=run_command, permission="terminal",
            side_effect=True, timeout_s=None,
            capability="terminal",
            summary="Run a shell command in the workspace.",
        ),
        ToolSpec(
            name="write_file", func=write_file, permission="write",
            side_effect=True, cacheable=True, capability="workspace",
            summary="Write UTF-8 text to a file.",
        ),
        ToolSpec(
            name="apply_patch", func=apply_patch, permission="write",
            side_effect=True, cacheable=True, capability="workspace",
            summary="Apply a unified diff to a file.",
        ),
        ToolSpec(
            name="git_diff", func=git_diff, permission="read",
            capability="git",
            summary="Show a unified diff for the workspace.",
        ),
        ToolSpec(
            name="search_code", func=file_tools.search_code, permission="read",
            timeout_s=DEFAULT_TOOL_TIMEOUT, capability="file_intelligence",
            summary="Full-text search over the workspace code index.",
        ),
        ToolSpec(
            name="read_symbol", func=file_tools.read_symbol, permission="read",
            timeout_s=DEFAULT_TOOL_TIMEOUT, capability="file_intelligence",
            summary="Read one function or class by name, with duplicate-read hints.",
        ),
        ToolSpec(
            name="index_status", func=file_tools.index_status, permission="read",
            timeout_s=DEFAULT_TOOL_TIMEOUT, capability="file_intelligence",
            summary="Report code index size, coverage and freshness.",
        ),
        ToolSpec(
            name="list_peers", func=list_peers, requires_collaboration=True,
            capability="collaboration",
            summary="List authorized collaboration targets.",
        ),
        ToolSpec(
            name="get_peer_status", func=get_peer_status,
            requires_collaboration=True, capability="collaboration",
            summary="Read-only status snapshot of a peer session.",
        ),
        ToolSpec(
            name="send_message", func=send_message, requires_collaboration=True,
            side_effect=True, capability="collaboration",
            summary="Hand a message to a peer session.",
        ),
        ToolSpec(
            name="finish_collaboration", func=finish_collaboration,
            requires_collaboration=True, side_effect=True,
            capability="collaboration",
            summary="Close the active collaboration.",
        ),
        ToolSpec(
            name="report_verdict", func=report_verdict, requires_group=True,
            side_effect=True, capability="collaboration",
            summary="Submit the group's final acceptance verdict (last speaker only).",
        ),
        ToolSpec(
            name="report_intent", func=report_intent, requires_group=True,
            side_effect=True, capability="collaboration",
            summary="Report your explicit intent status: blocked / need_info / handoff.",
        ),
        ToolSpec(
            name="report_done_criteria", func=report_done_criteria, requires_group=True,
            side_effect=True, capability="collaboration",
            summary="Report your done_criteria self-assessment and evidence (D-1 aggregate acceptance).",
        ),
        # ---- P1 元工具：human-in-the-loop / 预算自查 / 统一验证 ----------------
        ToolSpec(
            name="ask_user", func=ask_user, permission="read", side_effect=True,
            capability="collaboration",
            summary="Ask the user a blocking question and wait for a reply (pauses relay).",
        ),
        ToolSpec(
            name="budget_self_check", func=budget_self_check, permission="read",
            capability="runtime",
            summary="Read-only snapshot of the current task budget usage, limits and remaining.",
        ),
        ToolSpec(
            name="run_verification", func=run_verification, permission="terminal",
            side_effect=True, timeout_s=None, capability="terminal",
            summary="Run a unified test/lint/typecheck verification with auto-detected command.",
        ),
        ToolSpec(
            name="report_verification", func=report_verification, permission=None,
            requires_planning=True, verifier_only=True, side_effect=True,
            timeout_s=None, capability="task_planning",
            summary="Submit a legacy combined verifier verification_report to review.decided.",
        ),
        ToolSpec(
            name="report_review", func=report_review, permission=None,
            requires_planning=True, reviewer_gate_only=True, side_effect=True,
            timeout_s=None, capability="task_planning",
            summary="Reviewer A gate: submit test/conclusion review (pass advances to Verifier B).",
        ),
        ToolSpec(
            name="report_completion_review", func=report_completion_review, permission=None,
            requires_planning=True, completion_verifier_only=True, side_effect=True,
            timeout_s=None, capability="task_planning",
            summary="Verifier B gate: read-only completion audit against stage events and diff (no test rerun).",
        ),
        # ---- Phase 1a：结构化权限申请（申请本身只读，不授予权限）---------------
        ToolSpec(
            name="request_permission", func=request_permission, permission="read",
            side_effect=True, capability="runtime",
            summary="Submit a structured permission request (write/terminal/dangerous) to the human approval queue.",
        ),
        # ---- 双层任务规划 + 事件级阶段同步（仅规划任务上下文暴露）----------
        ToolSpec(
            name="create_task_plan", func=create_task_plan, permission="read",
            requires_planning=True, side_effect=True, capability="task_planning",
            summary="Create an agent v1 baseline proposal when no baseline exists (pending approval unless opted in).",
        ),
        ToolSpec(
            name="decide_task_baseline", func=decide_task_baseline, permission=None,
            requires_planning=True, side_effect=True, capability="task_planning",
            summary="Designated read-only approver decides a pending agent baseline (accept/reject/escalate).",
        ),
        ToolSpec(
            name="propose_plan_update", func=propose_plan_update, permission="read",
            requires_planning=True, side_effect=True, capability="task_planning",
            summary="Propose add/revise/drop on the task plan (agent iteration; baseline immutable).",
        ),
        ToolSpec(
            name="submit_stage_artifact", func=submit_stage_artifact, permission="read",
            requires_planning=True, side_effect=True, capability="task_planning",
            summary="Submit a stage artifact under revision lock (artifact.submitted).",
        ),
        ToolSpec(
            name="request_stage_review", func=request_stage_review, permission="read",
            requires_planning=True, side_effect=True, capability="task_planning",
            summary="Request review for the current stage revision (review.requested).",
        ),
        ToolSpec(
            name="decide_stage_review", func=decide_stage_review, permission="read",
            requires_planning=True, side_effect=True, capability="task_planning",
            summary="Submit a bound review decision: pass / rework / reject (review.decided).",
        ),
        # ---- 画布 / 代码图谱（规格 §9）------------------------------------
        ToolSpec(
            name="codegraph_status", func=codegraph_status, permission="read",
            capability="canvas", summary="Read the current code-graph index status.",
        ),
        ToolSpec(
            name="codegraph_index", func=codegraph_index, permission="read",
            side_effect=True, capability="canvas",
            summary="Request an index job for the session workspace (no implicit force).",
        ),
        ToolSpec(
            name="codegraph_search", func=codegraph_search, permission="read",
            capability="canvas", summary="Search the code graph (read-only).",
        ),
        ToolSpec(
            name="codegraph_relations", func=codegraph_relations, permission="read",
            capability="canvas", summary="Read-only bounded relation query around a node.",
        ),
        ToolSpec(
            name="canvas_open", func=canvas_open, permission="read",
            side_effect=True, capability="canvas",
            summary="Open a code-structure/dependency/mindmap canvas for this session.",
        ),
        ToolSpec(
            name="canvas_get", func=canvas_get, permission="read",
            capability="canvas", summary="Read a canvas document summary and revision.",
        ),
        ToolSpec(
            name="canvas_expand", func=canvas_expand, permission="read",
            side_effect=True, capability="canvas",
            summary="Expand a canvas node (bounded projection).",
        ),
        ToolSpec(
            name="canvas_highlight", func=canvas_highlight, permission="read",
            side_effect=True, capability="canvas",
            summary="Highlight canvas nodes (UI view change).",
        ),
        ToolSpec(
            name="canvas_patch", func=canvas_patch, permission="canvas_edit",
            side_effect=True, capability="canvas",
            summary="Edit the business mind-map document (requires canvas_edit).",
        ),
    ])
    registry.register_source(ToolSource(
        name="mcp:agent-workbench",
        kind="mcp",
        executable=True,
        transport="stdio",
        tools=("read_file", "write_file", "list_dir", "run_command"),
        boundary="仅 web_agent 路线；本地 stdio 拉起 agent_workbench.mcp_server；权限经 AW_MCP_PERMS 传入",
        note="签名与本地 FileSystem 不同（read_file 用 max_bytes），不可与本地同名工具视为同一实现",
    ))
    registry.register_source(ToolSource(
        name="skills",
        kind="skills",
        executable=False,
        transport="none",
        boundary="仓库内尚无 Skills 运行时；Prompt 级技能不是可执行工具",
        note="仅登记槽位；前端应显示“不支持”，不得伪造技能工具",
    ))
    return registry


_REGISTRY: ToolRegistry | None = None


def default_registry() -> ToolRegistry:
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = build_default_registry()
    return _REGISTRY
