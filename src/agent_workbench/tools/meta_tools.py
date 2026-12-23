"""P1 元工具：human-in-the-loop、任务预算自查、统一验证执行。

三个工具都只做「让 agent 能停下来问、能自我节制、能自证完成」的最小闭环，
不引入新的执行通道：验证复用 run_command 的权限/危险命令/副作用保护，
预算只读现有 TaskBudgetService，提问复用结构化意图信号或会话级事件。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic_ai import RunContext

from agent_workbench.runtime.verification import (
    baseline_integrity_check,
    git_workspace_state,
    validate_verifier_command,
)
from agent_workbench.tools.context import SessionDeps
from agent_workbench.tools.workspace_tools import run_command


def _json(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _resolve_verifier_commit_sha(deps: SessionDeps) -> str | None:
    """Reviewed commit bound to this verifier turn (artifact.commit_sha)."""
    raw = str(getattr(deps, "verifier_commit_sha", None) or "").strip()
    if raw:
        return raw
    planning = getattr(deps, "planning", None)
    task_id = getattr(deps, "planning_task_id", None)
    stage_id = getattr(deps, "verifier_stage_id", None)
    revision = getattr(deps, "verifier_revision", None)
    if planning is None or not task_id or not stage_id or revision is None:
        return None
    try:
        cslice = planning.build_causal_slice(str(task_id), str(stage_id), int(revision))
        return str(((cslice or {}).get("artifact") or {}).get("commit_sha") or "").strip() or None
    except Exception:  # noqa: BLE001 - resolution failure handled as unbound/legacy
        return None


def _verifier_commit_guard(
    deps: SessionDeps, root: Path | None,
) -> tuple[str | None, dict[str, Any], dict[str, Any] | None]:
    """Fail-closed: verifier must run on the reviewed artifact.commit_sha, clean.

    Returns ``(expected_commit, workspace_state, error_payload)``. Missing
    commit_sha, non-git workspace, HEAD mismatch, or tracked dirty files all refuse
    verification with ``VERIFIER_WORKSPACE_NOT_AT_COMMIT``.
    """
    expected = _resolve_verifier_commit_sha(deps)
    state = git_workspace_state(root)
    if not expected:
        return None, state, {
            "status": "error", "error_code": "VERIFIER_WORKSPACE_NOT_AT_COMMIT",
            "error": (
                "VERIFIER_WORKSPACE_NOT_AT_COMMIT: 被审 artifact 缺少 commit_sha，"
                "无法把验证绑定到明确 commit；请 producer 带 commit_sha 重新提交"
            ),
            "expected_commit": None,
            "workspace_head_at_verify": state.get("head"),
            "dirty": state.get("dirty"),
        }
    if not state.get("is_git"):
        return expected, state, {
            "status": "error", "error_code": "VERIFIER_WORKSPACE_NOT_AT_COMMIT",
            "error": "VERIFIER_WORKSPACE_NOT_AT_COMMIT: 验证工作区不是 git 仓库，无法绑定被审 commit",
            "expected_commit": expected, "workspace_head_at_verify": None, "dirty": None,
        }
    if str(state.get("head") or "") != expected:
        return expected, state, {
            "status": "error", "error_code": "VERIFIER_WORKSPACE_NOT_AT_COMMIT",
            "error": (
                "VERIFIER_WORKSPACE_NOT_AT_COMMIT: 工作区 HEAD="
                f"{state.get('head')} 与被审 commit_sha={expected} 不一致；"
                "审的是 commit，必须先把验证工作区对齐到被审 commit"
            ),
            "expected_commit": expected,
            "workspace_head_at_verify": state.get("head"),
            "dirty": state.get("dirty"),
        }
    if state.get("dirty"):
        return expected, state, {
            "status": "error", "error_code": "VERIFIER_WORKSPACE_NOT_AT_COMMIT",
            "error": (
                "VERIFIER_WORKSPACE_NOT_AT_COMMIT: 工作区存在未提交的跟踪文件改动 "
                f"({', '.join((state.get('dirty_files') or [])[:5])})；"
                "无法证明测试针对被审 commit，需等待 producer idle 或使用隔离 worktree"
            ),
            "expected_commit": expected,
            "workspace_head_at_verify": state.get("head"),
            "dirty": True,
            "dirty_files": state.get("dirty_files") or [],
        }
    return expected, state, None


async def ask_user(
    ctx: RunContext[SessionDeps],
    question: str,
    details: str = "",
) -> str:
    """向用户提出一个阻塞性问题，并暂停自动接力等待人工回复（human-in-the-loop）。

    当你缺少只有用户能提供的信息、需要用户拍板或授权时使用；不要自行编造答案。
    群组任务 / 自动接力协作中会写入 need_info 信号并暂停接力；单聊会记录
    会话级待回复问题并发出 session_status 事件。调用后请简短说明正在等待用户，
    不要继续假装任务已完成。

    Args:
        question: 需要用户回答的核心问题（一句话，尽量具体）。
        details: 可选背景、选项或需要用户确认的材料说明。
    """
    deps = ctx.deps
    clean_question = (question or "").strip()[:2000]
    clean_details = (details or "").strip()[:4000]
    if not clean_question:
        return _json({"status": "error", "error": "question 不能为空"})
    if deps.group_intent_signal is not None:
        result = await deps.group_intent_signal(
            "need_info",
            clean_question,
            {
                "source": "ask_user",
                "question": clean_question,
                "details": clean_details,
            },
        )
        return _json({
            "status": "waiting_user" if result.get("status") == "ok" else "error",
            "scope": "group" if deps.group_id else "collab",
            "question": clean_question,
            "details": clean_details,
            "signal": result,
            "message": "已记录问题并暂停自动接力，等待用户回复；本轮不要再继续推进。",
        })
    if deps.user_question is not None:
        result = await deps.user_question(clean_question, clean_details)
        return _json({
            "status": "waiting_user" if result.get("status") == "ok" else "error",
            "scope": "session",
            "question": clean_question,
            "details": clean_details,
            "question_record": result,
            "message": "已向用户提问并等待回复；本轮不要再继续推进。",
        })
    return _json({"status": "denied", "error": "当前会话未接入 human-in-the-loop 提问通道"})


async def budget_self_check(ctx: RunContext[SessionDeps]) -> str:
    """只读查询当前任务预算：已用量、上限、剩余量与是否已被阻塞。

    在长任务或多轮工具循环中定期调用，以便在预算耗尽前收敛范围、暂停并
    向用户报告，而不是被运行时强制暂停。无关联任务时返回 available=false。
    """
    deps = ctx.deps
    if deps.budget_snapshot is None:
        return _json({
            "available": False,
            "reason": "当前会话没有关联任务的预算上下文",
        })
    snapshot = await deps.budget_snapshot()
    return _json(snapshot)


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _package_scripts(root: Path) -> dict[str, Any]:
    raw = _read_text(root / "package.json")
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    scripts = data.get("scripts")
    return scripts if isinstance(scripts, dict) else {}


def detect_verification_command(
    root: Path, kind: str,
) -> tuple[str | None, str]:
    """按工作区文件自动探测某类验证命令；返回 (command, 探测依据)。"""
    pyproject = _read_text(root / "pyproject.toml").lower()
    has_python = (
        (root / "pyproject.toml").exists()
        or (root / "pytest.ini").exists()
        or (root / "tests").is_dir()
    )
    scripts = _package_scripts(root)
    has_node = (root / "package.json").exists()

    if kind == "test":
        if has_python:
            return "python -m pytest -q", "检测到 Python 测试配置"
        if has_node and "test" in scripts:
            return "npm test", "检测到 package.json scripts.test"
        return None, "未检测到测试入口，请显式传入 command"
    if kind == "lint":
        if has_node and "lint" in scripts:
            return "npm run lint", "检测到 package.json scripts.lint"
        if (root / "ruff.toml").exists() or (root / ".ruff.toml").exists() or "ruff" in pyproject:
            return "python -m ruff check .", "检测到 ruff 配置"
        if has_node:
            return "npx eslint .", "检测到 package.json（回退 eslint）"
        return None, "未检测到 lint 入口，请显式传入 command"
    if kind == "typecheck":
        if has_node and "typecheck" in scripts:
            return "npm run typecheck", "检测到 package.json scripts.typecheck"
        if (root / "tsconfig.json").exists():
            return "npx tsc --noEmit", "检测到 tsconfig.json"
        if has_python and "mypy" in pyproject:
            return "python -m mypy .", "检测到 mypy 配置"
        return None, "未检测到 typecheck 入口，请显式传入 command"
    return None, "不支持的验证类型"


async def run_verification(
    ctx: RunContext[SessionDeps],
    kind: Literal["test", "lint", "typecheck"] = "test",
    command: str = "",
    cwd: str | None = None,
    timeout: float | None = None,
) -> str:
    """执行一次统一验证（test / lint / typecheck），返回退出码、输出与附件路径。

    不传 command 时按工作区文件自动探测（Python: pytest/ruff/mypy；
    Node: package.json scripts / tsc）。复用 run_command 的终端权限、危险命令
    拦截、超时与副作用保护；调用完成判据自报时请把本工具的 command 与退出码
    作为 evidence 上报。

    Args:
        kind: 验证类型：test | lint | typecheck。
        command: 可选显式命令；留空则自动探测。
        cwd: 可选工作区内的相对子目录（例如前端项目 web）。
        timeout: 可选超时秒数（0 < timeout <= 3600）。
    """
    deps = ctx.deps
    if deps.workspace_root is None:
        return _json({
            "status": "denied", "tool": "run_verification",
            "exit_code": None, "error": "NO_WORKSPACE: 尚未选择项目工作区",
            "stdout": "", "stderr": "", "duration_ms": 0,
        })
    verifier_mode = bool(getattr(deps, "verifier_mode", False))
    reviewer_gate_mode = bool(getattr(deps, "reviewer_gate_mode", False))
    binding_mode = verifier_mode or reviewer_gate_mode
    audit_readonly = bool(getattr(deps, "audit_readonly", False))
    readonly_verification = binding_mode or audit_readonly
    if not deps.permissions.get("terminal", False) and not readonly_verification:
        return _json({
            "status": "denied", "tool": "run_verification",
            "exit_code": None, "error": "当前会话未开启终端权限",
            "stdout": "", "stderr": "", "duration_ms": 0,
        })
    root = deps.workspace_root.resolve()
    expected_commit: str | None = None
    workspace_state: dict[str, Any] = {}
    if binding_mode:
        root_for_guard = deps.workspace_root.resolve() if deps.workspace_root else None
        expected_commit, workspace_state, guard_error = _verifier_commit_guard(deps, root_for_guard)
        if guard_error is not None:
            guard_error.update({
                "tool": "run_verification", "kind": kind,
                "exit_code": None, "stdout": "", "stderr": "", "duration_ms": 0,
            })
            return _json(guard_error)
    detect_root = root
    if cwd:
        try:
            candidate = (root / cwd).resolve(strict=False)
            candidate.relative_to(root)
            detect_root = candidate
        except Exception:  # noqa: BLE001
            return _json({
                "status": "denied", "tool": "run_verification",
                "exit_code": None, "error": "cwd 必须在授权工作区内",
                "stdout": "", "stderr": "", "duration_ms": 0,
            })
    explicit = (command or "").strip()
    if explicit:
        resolved_command = explicit
        detected_by = "explicit"
    else:
        resolved_command, detected_by = detect_verification_command(detect_root, kind)
        if readonly_verification and resolved_command and validate_verifier_command(resolved_command):
            # auto-detected npm scripts are not on the verifier whitelist; map to explicit safe binaries.
            if kind == "typecheck" and (detect_root / "tsconfig.json").exists():
                resolved_command, detected_by = "npx tsc --noEmit", "verifier 安全映射: tsconfig.json"
            elif kind == "lint" and (detect_root / "package.json").exists():
                resolved_command, detected_by = "npx eslint .", "verifier 安全映射: package.json"
            elif kind == "test" and (detect_root / "tests" / "baseline").is_dir() and (detect_root / "pyproject.toml").exists():
                resolved_command, detected_by = "python -m pytest -q tests/baseline", "verifier 基线测试"
            elif kind == "test" and (detect_root / "pyproject.toml").exists():
                resolved_command, detected_by = "python -m pytest -q", "verifier 安全映射: pytest"
            elif kind == "lint" and ((detect_root / "ruff.toml").exists() or (detect_root / ".ruff.toml").exists()):
                resolved_command, detected_by = "python -m ruff check .", "verifier 安全映射: ruff"
            elif kind == "typecheck" and (detect_root / "pyproject.toml").exists():
                resolved_command, detected_by = "python -m mypy .", "verifier 安全映射: mypy"
        if not resolved_command:
            return _json({
                "status": "error", "tool": "run_verification", "kind": kind,
                "exit_code": None, "error": detected_by,
                "stdout": "", "stderr": "", "duration_ms": 0,
            })
    if readonly_verification:
        denied_reason = validate_verifier_command(resolved_command)
        if denied_reason:
            return _json({
                "status": "denied", "tool": "run_verification", "kind": kind,
                "exit_code": None, "error": f"VERIFIER_COMMAND_DENIED: {denied_reason}",
                "command": resolved_command,
                "stdout": "", "stderr": "", "duration_ms": 0,
            })
    raw = await run_command(ctx, resolved_command, cwd=cwd, timeout=timeout)
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        data = {"status": "error", "exit_code": None, "stdout": str(raw), "stderr": ""}
    result = dict(data)
    result["tool"] = "run_verification"
    result["kind"] = kind
    result["command"] = resolved_command
    result["cwd"] = cwd
    result["detected_by"] = detected_by
    result["passed"] = result.get("exit_code") == 0
    tool_call_id = getattr(ctx, "tool_call_id", None)
    if tool_call_id is not None:
        result["tool_call_id"] = str(tool_call_id)
    if binding_mode:
        result["verified_commit"] = expected_commit
        result["workspace_head_at_verify"] = workspace_state.get("head")
        result["dirty"] = workspace_state.get("dirty")
        result["verification_binding"] = "commit" if expected_commit else "unbound"
    if binding_mode:
        checks = getattr(deps, "verifier_checks", None)
        if checks is not None:
            exit_code = result.get("exit_code")
            tail = ((result.get("stderr") or result.get("stdout") or "").strip().splitlines() or [""])[-1]
            checks.append({
                "name": f"{kind}:{resolved_command}"[:120],
                "cmd": resolved_command,
                "exit_code": int(exit_code) if isinstance(exit_code, int) else (0 if result.get("passed") else 1),
                "summary": ("passed" if result.get("passed") else f"exit={exit_code}") + (f" | {tail[:200]}" if tail else ""),
                "evidence": str(result.get("attachment_path") or ""),
                "tool_call_id": str(tool_call_id) if tool_call_id is not None else None,
            })
    return _json(result)


async def report_verification(
    ctx: RunContext[SessionDeps],
    decision: Literal["pass", "rework", "reject"],
    summary: str = "",
    suggestions: list[dict[str, str]] | None = None,
    causal_consistency: dict[str, Any] | None = None,
    rollback_to_stage_id: str | None = None,
    replan: bool = False,
) -> str:
    """提交 verifier 结构化验证报告并驱动 Stage-Gate review.decided。

    只读 verifier 专用：先调用 run_verification 跑基线/白名单检查，再调用本工具。
    exit code 权威：任一 check 失败时 pass 会被强制降级为 rework。rework 必须给
    suggestions（每条含 failed_criteria/reason/expected_change/scope_limit），
    reject 必须提供 rollback_to_stage_id 或 replan=true。

    方案 B 因果一致性必填：causal_consistency={"responds_to_ask":{"ok":bool,"detail":str}}。
    within_scope / intent_ref_correct / no_decision_conflict 由系统按事件切片判定，
    不接受 LLM 覆盖；任一因果检查失败时 pass 强制降级 rework（reject 不受限）。
    """
    deps = ctx.deps
    if not getattr(deps, "verifier_mode", False):
        return _json({"status": "denied", "tool": "report_verification", "error": "仅 verifier 角色可提交验证报告"})
    if deps.planning is None or not deps.planning_task_id:
        return _json({"status": "denied", "tool": "report_verification", "error": "当前会话未绑定任务规划"})
    stage_id = getattr(deps, "verifier_stage_id", None)
    revision = getattr(deps, "verifier_revision", None)
    if not stage_id or revision is None:
        return _json({"status": "denied", "tool": "report_verification", "error": "当前会话没有可评审的 verifier 阶段"})
    root = deps.workspace_root.resolve() if deps.workspace_root else None
    expected_commit, workspace_state, guard_error = _verifier_commit_guard(deps, root)
    if guard_error is not None:
        guard_error["tool"] = "report_verification"
        return _json(guard_error)
    checks = list(getattr(deps, "verifier_checks", None) or [])
    # 基线防篡改：每次报告前校验锁定哈希，并把基线 check 作为硬性检查加入。
    # 有被审 commit 时按 commit 内容校验（不是工作区当前状态）。
    baseline_row = None
    try:
        baseline_row = deps.planning.repo.planning.get_stage_baseline(str(stage_id))
    except Exception:  # noqa: BLE001
        baseline_row = None
    baseline_check = baseline_integrity_check(
        baseline_row, deps.workspace_root, commit_sha=expected_commit,
    )
    if baseline_check is not None:
        checks = [c for c in checks if c.get("name") != "baseline_tests"] + [baseline_check]
    if not checks:
        return _json({
            "status": "error", "tool": "report_verification",
            "error": "尚未运行任何验证：请先调用 run_verification（至少基线/测试命令）",
        })
    from agent_workbench.domain.entities import utc_now

    replay = {
        # replay.commit = 被审 artifact 的 commit_sha（不是阶段基线 commit）。
        "commit": expected_commit,
        "env": {
            "workspace_root": str(deps.workspace_root) if deps.workspace_root else None,
            "session_id": deps.session_id,
            "verified_at": utc_now(),
            "verified_commit": expected_commit,
            "workspace_head_at_verify": workspace_state.get("head"),
            "dirty": workspace_state.get("dirty"),
            "verification_binding": "commit" if expected_commit else "unbound",
        },
        "commands": [c.get("cmd") for c in checks if c.get("cmd")],
        "baseline_commit": getattr(deps, "verifier_baseline_commit", None),
        "verified_commit": expected_commit,
        "workspace_head_at_verify": workspace_state.get("head"),
        "dirty": workspace_state.get("dirty"),
        "verification_binding": "commit" if expected_commit else "unbound",
    }
    try:
        result = await deps.planning.report_verification_async(
            deps.planning_task_id, str(stage_id), int(revision),
            requested_decision=decision, summary=summary or "",
            checks=checks, suggestions=suggestions or [], replay=replay,
            causal_consistency=causal_consistency,
            actor_session_id=deps.session_id,
            rollback_to_stage_id=rollback_to_stage_id, replan=bool(replan),
        )
    except Exception as exc:  # noqa: BLE001
        return _json({"status": "error", "tool": "report_verification", "error": str(exc)})
    report = result.get("verification_report") or {}
    events = result.get("events") or []
    return _json({
        "status": "success",
        "tool": "report_verification",
        "decision": report.get("decision"),
        "requested_decision": report.get("requested_decision"),
        "objective_passed": report.get("objective_passed"),
        "causal_passed": report.get("causal_passed"),
        "causal_consistency": report.get("causal_consistency"),
        "report": report,
        "events": [e.get("kind") for e in events],
        "derived": [d.get("kind") for d in (result.get("derived") or [])],
    })


async def report_review(
    ctx: RunContext[SessionDeps],
    decision: Literal["pass", "rework", "reject"],
    summary: str = "",
    suggestions: list[dict[str, str]] | None = None,
    rollback_to_stage_id: str | None = None,
    replan: bool = False,
) -> str:
    """Reviewer A（第一道关口）：跑测试并审核 Worker 结论。

    只读 Reviewer A 专用：先调用 run_verification 跑基线/白名单检查，再调用本工具。
    pass 只把阶段推进到 awaiting_verification，不会直接完成阶段；exit code 权威，
    任一 check 失败时 pass 会被强制降级为 rework。rework 建议每条含
    failed_criteria / reason / expected_change / scope_limit。reject 需提供
    rollback_to_stage_id 或 replan=true。
    """
    deps = ctx.deps
    if not getattr(deps, "reviewer_gate_mode", False):
        return _json({"status": "denied", "tool": "report_review", "error": "仅 Reviewer A 角色可提交评审报告"})
    if deps.planning is None or not deps.planning_task_id:
        return _json({"status": "denied", "tool": "report_review", "error": "当前会话未绑定任务规划"})
    stage_id = getattr(deps, "verifier_stage_id", None)
    revision = getattr(deps, "verifier_revision", None)
    if not stage_id or revision is None:
        return _json({"status": "denied", "tool": "report_review", "error": "当前会话没有可评审的 Reviewer 阶段"})
    root = deps.workspace_root.resolve() if deps.workspace_root else None
    expected_commit, workspace_state, guard_error = _verifier_commit_guard(deps, root)
    if guard_error is not None:
        guard_error["tool"] = "report_review"
        return _json(guard_error)
    checks = list(getattr(deps, "verifier_checks", None) or [])
    baseline_row = None
    try:
        baseline_row = deps.planning.repo.planning.get_stage_baseline(str(stage_id))
    except Exception:  # noqa: BLE001
        baseline_row = None
    baseline_check = baseline_integrity_check(
        baseline_row, deps.workspace_root, commit_sha=expected_commit,
    )
    if baseline_check is not None:
        checks = [c for c in checks if c.get("name") != "baseline_tests"] + [baseline_check]
    if not checks:
        return _json({
            "status": "error", "tool": "report_review",
            "error": "尚未运行任何验证：请先调用 run_verification（至少基线/测试命令）",
        })
    from agent_workbench.domain.entities import utc_now

    replay = {
        "commit": expected_commit,
        "env": {
            "workspace_root": str(deps.workspace_root) if deps.workspace_root else None,
            "session_id": deps.session_id,
            "verified_at": utc_now(),
            "verified_commit": expected_commit,
            "workspace_head_at_verify": workspace_state.get("head"),
            "dirty": workspace_state.get("dirty"),
            "verification_binding": "commit" if expected_commit else "unbound",
        },
        "commands": [c.get("cmd") for c in checks if c.get("cmd")],
        "baseline_commit": getattr(deps, "verifier_baseline_commit", None),
        "verified_commit": expected_commit,
        "workspace_head_at_verify": workspace_state.get("head"),
        "dirty": workspace_state.get("dirty"),
        "verification_binding": "commit" if expected_commit else "unbound",
    }
    try:
        result = await deps.planning.report_review_async(
            deps.planning_task_id, str(stage_id), int(revision),
            requested_decision=decision, summary=summary or "",
            checks=checks, suggestions=suggestions or [], replay=replay,
            actor_session_id=deps.session_id,
            rollback_to_stage_id=rollback_to_stage_id, replan=bool(replan),
        )
    except Exception as exc:  # noqa: BLE001
        return _json({"status": "error", "tool": "report_review", "error": str(exc)})
    report = result.get("verification_report") or {}
    events = result.get("events") or []
    return _json({
        "status": "success",
        "tool": "report_review",
        "gate_role": "reviewer",
        "decision": report.get("decision"),
        "requested_decision": report.get("requested_decision"),
        "objective_passed": report.get("objective_passed"),
        "report": report,
        "events": [e.get("kind") for e in events],
        "derived": [d.get("kind") for d in (result.get("derived") or [])],
        "message": (
            "Reviewer A passed; stage is now awaiting independent Verifier B completion review."
            if report.get("decision") == "pass" else "Reviewer A decision recorded."
        ),
    })


async def report_completion_review(
    ctx: RunContext[SessionDeps],
    decision: Literal["pass", "rework", "reject"],
    summary: str = "",
    causal_consistency: dict[str, Any] | None = None,
    suggestions: list[dict[str, str]] | None = None,
    rollback_to_stage_id: str | None = None,
    replan: bool = False,
) -> str:
    """Verifier B（第二道关口）：只读对照任务事件/diff/报告审“这一关是否真正完成”。

    不跑测试（也没有 run_verification 工具）；依据 <causal-context> 事件切片、
    artifact/commit diff、exit criteria 与 Reviewer A 报告独立签字。
    causal_consistency 必填：{"responds_to_ask":{"ok":bool,"detail":str}}；
    within_scope / intent_ref_correct / no_decision_conflict 由系统规则判定。
    只有 Verifier B 的 pass 才让阶段 passed 并解锁下一关。
    """
    deps = ctx.deps
    if not getattr(deps, "completion_verifier_mode", False):
        return _json({"status": "denied", "tool": "report_completion_review", "error": "仅 Verifier B 角色可提交完成度验证报告"})
    if deps.planning is None or not deps.planning_task_id:
        return _json({"status": "denied", "tool": "report_completion_review", "error": "当前会话未绑定任务规划"})
    stage_id = getattr(deps, "verifier_stage_id", None)
    revision = getattr(deps, "verifier_revision", None)
    if not stage_id or revision is None:
        return _json({"status": "denied", "tool": "report_completion_review", "error": "当前会话没有可验证的 Verifier 阶段"})
    try:
        result = await deps.planning.report_completion_review_async(
            deps.planning_task_id, str(stage_id), int(revision),
            requested_decision=decision, summary=summary or "",
            causal_consistency=causal_consistency, suggestions=suggestions or [],
            actor_session_id=deps.session_id,
            rollback_to_stage_id=rollback_to_stage_id, replan=bool(replan),
        )
    except Exception as exc:  # noqa: BLE001
        return _json({"status": "error", "tool": "report_completion_review", "error": str(exc)})
    report = result.get("verification_report") or {}
    events = result.get("events") or []
    return _json({
        "status": "success",
        "tool": "report_completion_review",
        "gate_role": "verifier",
        "decision": report.get("decision"),
        "requested_decision": report.get("requested_decision"),
        "causal_passed": report.get("causal_passed"),
        "causal_consistency": report.get("causal_consistency"),
        "report": report,
        "events": [e.get("kind") for e in events],
        "derived": [d.get("kind") for d in (result.get("derived") or [])],
    })