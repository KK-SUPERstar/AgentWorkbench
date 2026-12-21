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

from agent_workbench.tools.context import SessionDeps
from agent_workbench.tools.workspace_tools import run_command


def _json(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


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
    if not deps.permissions.get("terminal", False):
        return _json({
            "status": "denied", "tool": "run_verification",
            "exit_code": None, "error": "当前会话未开启终端权限",
            "stdout": "", "stderr": "", "duration_ms": 0,
        })
    root = deps.workspace_root.resolve()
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
        if not resolved_command:
            return _json({
                "status": "error", "tool": "run_verification", "kind": kind,
                "exit_code": None, "error": detected_by,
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
    return _json(result)