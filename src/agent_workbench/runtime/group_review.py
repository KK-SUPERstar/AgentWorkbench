"""Single-worker / dual-reviewer round evidence and deterministic gate.

This module is intentionally pure: it has no database, Agent Harness, workspace
mutator, or model client.  The legacy group relay remains the existing seam; this
code defines the frozen evidence contract and deterministic decision that a
future ChatReviewer / GateEngine can consume without letting a model schedule
the next executor or carry free-form conversation state.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any, Mapping, Sequence

from agent_workbench.runtime.turn_policy import deep_freeze


class ReviewVerdict(str, Enum):
    PASS = "PASS"
    REWORK = "REWORK"
    INVALID = "INVALID"


class GateStatus(str, Enum):
    COMPLETE = "COMPLETE"
    REWORK = "REWORK"
    BLOCKED = "BLOCKED"


REVIEWER_A = "reviewer_a"
REVIEWER_B = "reviewer_b"
REVIEWER_IDS = (REVIEWER_A, REVIEWER_B)
SEVERITIES = ("P0", "P1", "P2", "P3", "INFO")
_BLOCKING_SEVERITIES = frozenset({"P0", "P1", "P2"})


class ReviewPayloadError(ValueError):
    """A reviewer response cannot be parsed into a structured ReviewResult."""


@dataclass(frozen=True, slots=True)
class ReviewFinding:
    severity: str
    reason: str
    file: str | None = None
    line: int | None = None
    required_fix: str | None = None


@dataclass(frozen=True, slots=True)
class ReviewResult:
    round_id: str
    reviewer_id: str
    verdict: ReviewVerdict
    findings: tuple[ReviewFinding, ...] = ()
    summary: str = ""
    raw: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))


@dataclass(frozen=True, slots=True)
class RoundEvidence:
    group_id: str
    task_id: str
    round_no: int
    objective: str
    worker_reply: str
    baseline_snapshot: Mapping[str, Any]
    final_snapshot: Mapping[str, Any]
    diff: str
    changed_files: tuple[str, ...]
    tool_records: tuple[Mapping[str, Any], ...]
    test_results: tuple[Mapping[str, Any], ...]
    acceptance_criteria: tuple[str, ...]
    worker_session_id: str | None = None
    worker_turn_id: str | None = None
    prior_rework: tuple[ReviewResult, ...] = ()
    evidence_hash: str = ""


@dataclass(frozen=True, slots=True)
class GateDecision:
    status: GateStatus
    reasons: tuple[str, ...]
    findings: tuple[ReviewFinding, ...]
    blocked_by: tuple[str, ...]
    pass_count: int


def _freeze_mapping(value: Any) -> Any:
    return deep_freeze(value)


def _text(value: Any, *, field_name: str, payload: Any) -> str:
    text = str(value or "").strip()
    if not text:
        raise ReviewPayloadError(f"审核结果缺少 {field_name}")
    return text


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _trim_text(value: Any) -> str:
    return str(value or "").strip()


def _parse_line(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ReviewPayloadError("finding.line 必须是整数或 null")
    if value < 1:
        raise ReviewPayloadError("finding.line 必须从 1 开始")
    return value


def _parse_finding(raw: Any) -> ReviewFinding:
    if not isinstance(raw, Mapping):
        raise ReviewPayloadError("finding 必须是对象")
    severity = str(raw.get("severity") or "P2").strip().upper()
    if severity not in SEVERITIES:
        raise ReviewPayloadError(f"未知 finding 严重级别：{severity}")
    reason = _text(raw.get("reason"), field_name="reason", payload=raw)
    file_path = _optional_text(raw.get("file"))
    line = _parse_line(raw.get("line"))
    required_fix = _optional_text(raw.get("required_fix"))
    return ReviewFinding(
        severity=severity,
        reason=reason,
        file=file_path,
        line=line,
        required_fix=required_fix,
    )


def parse_review_result(
    payload: Any,
    *,
    reviewer_id: str,
    expected_round_id: str,
) -> ReviewResult:
    """Parse one reviewer's structured response.

    Structural identity/round mismatches raise :class:`ReviewPayloadError`; the
    gate treats those exactly like a timeout or invalid response and must not
    release the group.
    """
    if not isinstance(payload, Mapping):
        raise ReviewPayloadError("审核结果必须是对象")
    round_id = _text(payload.get("round_id"), field_name="round_id", payload=payload)
    if round_id != expected_round_id:
        raise ReviewPayloadError(f"审核轮次不匹配：期望 {expected_round_id}，收到 {round_id}")

    reviewer = _text(payload.get("reviewer_id"), field_name="reviewer_id", payload=payload)
    if reviewer != reviewer_id:
        raise ReviewPayloadError(f"审核者身份不匹配：期望 {reviewer_id}，收到 {reviewer}")

    verdict_raw = str(payload.get("verdict") or "").strip().upper()
    try:
        verdict = ReviewVerdict(verdict_raw)
    except ValueError as exc:
        raise ReviewPayloadError(f"未知 verdict：{verdict_raw or '<empty>'}") from exc

    raw_findings = payload.get("findings") or []
    if not isinstance(raw_findings, Sequence) or isinstance(raw_findings, str):
        raise ReviewPayloadError("findings 必须是数组")
    findings = tuple(_parse_finding(item) for item in raw_findings)
    summary = _optional_text(payload.get("summary")) or ""

    return ReviewResult(
        round_id=round_id,
        reviewer_id=reviewer,
        verdict=verdict,
        findings=findings,
        summary=summary,
        raw=_freeze_mapping(dict(payload)),
    )


def _json_ready(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _json_ready(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_ready(item) for item in value]
    return value


def json_ready(value: Any) -> Any:
    """把冻结的 evidence/review 结构转回可 JSON 序列化的普通结构。"""
    return _json_ready(value)


def evidence_hash(evidence: RoundEvidence) -> str:
    """Stable content hash for immutable round evidence."""
    canonical = json.dumps(
        _json_ready(
            {
                "group_id": evidence.group_id,
                "task_id": evidence.task_id,
                "round_no": evidence.round_no,
                "worker_session_id": evidence.worker_session_id,
                "worker_turn_id": evidence.worker_turn_id,
                "objective": evidence.objective,
                "acceptance_criteria": list(evidence.acceptance_criteria),
                "baseline_snapshot": evidence.baseline_snapshot,
                "final_snapshot": evidence.final_snapshot,
                "diff": evidence.diff,
                "changed_files": list(evidence.changed_files),
                "tool_records": [dict(record) for record in evidence.tool_records],
                "test_results": [dict(record) for record in evidence.test_results],
                "worker_reply": evidence.worker_reply,
                "prior_rework": [_result_payload(item) for item in evidence.prior_rework],
            }
        ),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:20]


def _result_payload(result: ReviewResult) -> dict[str, Any]:
    return {
        "round_id": result.round_id,
        "reviewer_id": result.reviewer_id,
        "verdict": result.verdict.value,
        "summary": result.summary,
        "findings": [
            {
                "severity": item.severity,
                "file": item.file,
                "line": item.line,
                "reason": item.reason,
                "required_fix": item.required_fix,
            }
            for item in result.findings
        ],
    }


def build_round_evidence(
    *,
    group_id: str,
    task_id: str,
    round_no: int,
    objective: str,
    worker_reply: str,
    baseline_snapshot: Mapping[str, Any] | None = None,
    final_snapshot: Mapping[str, Any] | None = None,
    diff: str = "",
    changed_files: Sequence[str] | None = None,
    tool_records: Sequence[Mapping[str, Any]] | None = None,
    test_results: Sequence[Mapping[str, Any]] | None = None,
    acceptance_criteria: Sequence[str] | None = None,
    worker_session_id: str | None = None,
    worker_turn_id: str | None = None,
    prior_rework: Sequence[ReviewResult] | None = None,
) -> RoundEvidence:
    """Freeze and hash a worker round's program-collected evidence."""
    evidence = RoundEvidence(
        group_id=_text(group_id, field_name="group_id", payload=None),
        task_id=_text(task_id, field_name="task_id", payload=None),
        round_no=int(round_no),
        objective=_trim_text(objective),
        worker_reply=_trim_text(worker_reply),
        baseline_snapshot=_freeze_mapping(baseline_snapshot or {}),
        final_snapshot=_freeze_mapping(final_snapshot or {}),
        diff=str(diff or ""),
        changed_files=tuple(str(path).strip() for path in (changed_files or []) if str(path).strip()),
        tool_records=tuple(_freeze_mapping(record) for record in (tool_records or [])),
        test_results=tuple(_freeze_mapping(record) for record in (test_results or [])),
        acceptance_criteria=tuple(
            str(item).strip() for item in (acceptance_criteria or []) if str(item).strip()
        ),
        worker_session_id=worker_session_id,
        worker_turn_id=worker_turn_id,
        prior_rework=tuple(prior_rework or []),
        evidence_hash="",
    )
    hashed = RoundEvidence(
        **{
            "group_id": evidence.group_id,
            "task_id": evidence.task_id,
            "round_no": evidence.round_no,
            "objective": evidence.objective,
            "worker_reply": evidence.worker_reply,
            "baseline_snapshot": evidence.baseline_snapshot,
            "final_snapshot": evidence.final_snapshot,
            "diff": evidence.diff,
            "changed_files": evidence.changed_files,
            "tool_records": evidence.tool_records,
            "test_results": evidence.test_results,
            "acceptance_criteria": evidence.acceptance_criteria,
            "worker_session_id": evidence.worker_session_id,
            "worker_turn_id": evidence.worker_turn_id,
            "prior_rework": evidence.prior_rework,
            "evidence_hash": evidence_hash(evidence),
        }
    )
    return hashed


def evidence_to_payload(evidence: RoundEvidence) -> dict[str, Any]:
    """JSON-safe serialization for journaling, events, and later reviewer injection."""
    return {
        "group_id": evidence.group_id,
        "task_id": evidence.task_id,
        "round_no": evidence.round_no,
        "objective": evidence.objective,
        "worker_reply": evidence.worker_reply,
        "baseline_snapshot": dict(evidence.baseline_snapshot),
        "final_snapshot": dict(evidence.final_snapshot),
        "diff": evidence.diff,
        "changed_files": list(evidence.changed_files),
        "tool_records": [dict(record) for record in evidence.tool_records],
        "test_results": [dict(record) for record in evidence.test_results],
        "acceptance_criteria": list(evidence.acceptance_criteria),
        "worker_session_id": evidence.worker_session_id,
        "worker_turn_id": evidence.worker_turn_id,
        "prior_rework": [_result_payload(item) for item in evidence.prior_rework],
        "evidence_hash": evidence.evidence_hash,
    }


def check_round_evidence(evidence: RoundEvidence) -> tuple[str, ...]:
    """Return blocking evidence gaps; missing diagnostic records are not listed here."""
    issues: list[str] = []
    if not evidence.objective:
        issues.append("缺少原始任务/验收目标")
    if not evidence.worker_reply:
        issues.append("缺少 Worker 最终回复")
    if not evidence.worker_turn_id:
        issues.append("缺少 Worker 执行轮次绑定")
    if not evidence.final_snapshot:
        issues.append("缺少结束快照")
    return tuple(issues)


def _contradictory_findings(result: ReviewResult) -> list[ReviewFinding]:
    return [
        item
        for item in result.findings
        if item.severity in _BLOCKING_SEVERITIES or item.required_fix
    ]


def _dedup_findings(findings: Sequence[ReviewFinding]) -> tuple[ReviewFinding, ...]:
    seen: set[tuple[Any, ...]] = set()
    unique: list[ReviewFinding] = []
    for item in findings:
        key = (item.severity, item.file, item.line, item.reason, item.required_fix)
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return tuple(unique)


def decide_reviews(
    reviewer_a: ReviewResult | None,
    reviewer_b: ReviewResult | None,
    *,
    errors: Mapping[str, str] | None = None,
) -> GateDecision:
    """Deterministic two-reviewer gate.

    Missing reviewers, parser errors, INVALID verdicts, or contradictory PASS
    payloads block release.  A REWORK from either reviewer returns the round to
    the single worker; only two clean PASS verdicts complete the round.
    """
    error_map = dict(errors or {})
    results = {REVIEWER_A: reviewer_a, REVIEWER_B: reviewer_b}
    reasons: list[str] = []
    blocked_by: list[str] = []
    terminal_blocked: list[str] = []
    blocking_findings: list[ReviewFinding] = []
    pass_count = 0

    for reviewer_id in REVIEWER_IDS:
        result = results[reviewer_id]
        error = error_map.get(reviewer_id)
        if result is None or error:
            blocked_by.append(reviewer_id)
            terminal_blocked.append(reviewer_id)
            reasons.append(f"{reviewer_id} 未返回有效审核结果：{error or '缺失'}")
            continue
        if result.reviewer_id != reviewer_id:
            blocked_by.append(reviewer_id)
            terminal_blocked.append(reviewer_id)
            reasons.append(f"{reviewer_id} 审核者身份错误")
            continue
        if result.verdict is ReviewVerdict.INVALID:
            blocked_by.append(reviewer_id)
            terminal_blocked.append(reviewer_id)
            reasons.append(f"{reviewer_id} 返回无效审核结论")
            continue

        contradictory = _contradictory_findings(result)
        if result.verdict is ReviewVerdict.PASS and contradictory:
            blocked_by.append(reviewer_id)
            terminal_blocked.append(reviewer_id)
            reasons.append(f"{reviewer_id} 的 PASS 结论与阻塞性 findings 矛盾")
            blocking_findings.extend(contradictory)
            continue
        if result.verdict is ReviewVerdict.PASS:
            pass_count += 1
            continue

        blocked_by.append(reviewer_id)
        blocking_findings.extend(result.findings)
        reasons.append(f"{reviewer_id} 判定 REWORK")

    if blocked_by:
        status = GateStatus.BLOCKED if terminal_blocked else GateStatus.REWORK
        return GateDecision(
            status=status,
            reasons=tuple(reasons),
            findings=_dedup_findings(blocking_findings),
            blocked_by=tuple(blocked_by),
            pass_count=pass_count,
        )

    return GateDecision(
        status=GateStatus.COMPLETE,
        reasons=("双 Reviewer 均 PASS",),
        findings=(),
        blocked_by=(),
        pass_count=pass_count,
    )
