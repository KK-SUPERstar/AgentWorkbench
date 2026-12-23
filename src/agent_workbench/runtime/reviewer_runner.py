"""Pure Chat reviewer model calls.

This module intentionally does not build a workspace, shell, tool registry, or
legacy Agent Harness.  It calls a configured Pydantic AI model with a frozen
evidence payload, asks for a strict JSON object, and returns a structured
:class:`ReviewResult` (or a deterministic error).  Runtime orchestration still
decides concurrency, persistence, timeouts, and fallback semantics.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from typing import Any, Mapping

from pydantic_ai import Agent

from agent_workbench.domain.entities import ModelConfig
from agent_workbench.providers.factory import build_model, model_settings
from agent_workbench.runtime.group_review import (
    ReviewResult,
    ReviewVerdict,
    parse_review_result,
)


class ReviewerCallError(RuntimeError):
    """A reviewer model call could not produce a usable structured result."""


@dataclass(frozen=True, slots=True)
class ReviewerTarget:
    session_id: str | None
    agent_id: str | None
    system_prompt: str
    model_config: ModelConfig
    api_key: str | None


_JSON_BLOCK = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def _extract_json(text: str) -> Any:
    raw = str(text or "").strip()
    if not raw:
        raise ReviewerCallError("审核模型未返回内容")
    block = _JSON_BLOCK.search(raw)
    if block:
        raw = block.group(1).strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        first = raw.find("{")
        last = raw.rfind("}")
        if first >= 0 and last > first:
            try:
                return json.loads(raw[first : last + 1])
            except json.JSONDecodeError:
                pass
    raise ReviewerCallError("审核模型返回不是合法 JSON")


def _review_prompt(evidence: Mapping[str, Any], *, reviewer_id: str, round_id: str) -> str:
    evidence_text = json.dumps(dict(evidence), ensure_ascii=False, indent=2)
    return (
        "你是纯 Chat 审核者。禁止读取工作区、终端、文件或工具；以下由运行时程序冻结的证据"
        "是唯一依据。\n\n"
        f"round_id={round_id}\n"
        f"reviewer_id={reviewer_id}\n\n"
        "只返回一个 JSON 对象，不要 Markdown 代码块外的解释文字，字段：\n"
        "- round_id: 必须原样返回本消息的 round_id\n"
        "- reviewer_id: 必须原样返回本消息的 reviewer_id\n"
        '- verdict: PASS / REWORK / INVALID 之一\n'
        "- summary: 简短结论字符串\n"
        "- findings: 数组，每项含 severity(P0/P1/P2/P3/INFO)、file(字符串或 null)、"
        "line(整数或 null)、reason、required_fix(字符串或 null)\n\n"
        "PASS 仅在证据满足验收标准且没有阻塞问题时使用；证据缺失、模型不可用或你无法"
        "依据证据判断时返回 INVALID，不要替 Worker 编造结论。\n\n"
        "冻结证据：\n"
        f"{evidence_text}\n"
    )


def _system_prompt(base: str, *, reviewer_id: str) -> str:
    prefix = (
        "你是双审 Gate 中的纯 Chat 审核者。不持有工作区、终端、文件工具或执行权限；"
        "只根据运行时注入的冻结证据输出结构化审核结果。"
    )
    if not str(base or "").strip():
        return f"{prefix} 本次槽位：{reviewer_id}。"
    return f"{prefix}\n审核者配置：{str(base).strip()}\n本次槽位：{reviewer_id}。"


async def call_reviewer(
    target: ReviewerTarget,
    *,
    evidence: Mapping[str, Any],
    reviewer_id: str,
    round_id: str,
    timeout_s: float | None = None,
) -> ReviewResult:
    """Call one pure Chat reviewer and parse its structured response.

    Raises :class:`ReviewerCallError` on missing model/key, transport failure,
    malformed JSON, identity/round mismatch, or invalid verdict.  Callers
    persist the error and let :func:`decide_reviews` block the gate.
    """
    config = target.model_config
    if not config.model_id:
        raise ReviewerCallError("审核者模型未配置 model_id")
    if not target.api_key:
        raise ReviewerCallError("审核者模型缺少可用 API Key")

    try:
        model = build_model(config, target.api_key)
        agent = Agent(
            model,
            instructions=_system_prompt(target.system_prompt, reviewer_id=reviewer_id),
            model_settings=model_settings(config, thinking="off"),
        )
        prompt = _review_prompt(evidence, reviewer_id=reviewer_id, round_id=round_id)
        deadline = float(timeout_s or config.timeout_s or 180.0)
        async with asyncio.timeout(deadline):
            run_result = await agent.run(prompt)
        output = str(getattr(run_result, "output", "") or "")
    except ReviewerCallError:
        raise
    except asyncio.TimeoutError as exc:
        raise ReviewerCallError("审核模型超时") from exc
    except Exception as exc:  # noqa: BLE001 - transport/provider errors become gate blockers
        raise ReviewerCallError(f"审核模型调用失败：{type(exc).__name__}: {exc}") from exc

    payload = _extract_json(output)
    try:
        result = parse_review_result(payload, reviewer_id=reviewer_id, expected_round_id=round_id)
    except Exception as exc:  # noqa: BLE001 - reuse parser message as gate evidence
        raise ReviewerCallError(str(exc)) from exc
    return ReviewResult(
        round_id=result.round_id,
        reviewer_id=result.reviewer_id,
        verdict=result.verdict if result.verdict is not ReviewVerdict.INVALID else result.verdict,
        findings=result.findings,
        summary=result.summary,
        raw=result.raw,
    )
