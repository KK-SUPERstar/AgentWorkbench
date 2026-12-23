"""Collect durable round evidence from a Worker's completed turn.

This layer reads only repository records and the shared workspace; it does not
call a model, start a reviewer harness, mutate state, or schedule the next
member.  The frozen :class:`RoundEvidence` is then available to the future
dual-reviewer gate and to audit/debug events.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Mapping, Sequence

from agent_workbench.domain.entities import AGENT_MODE_CHAT_REVIEWER
from agent_workbench.runtime.group_review import (
    RoundEvidence,
    build_round_evidence,
)

TEST_TOOL_NAMES = frozenset({"run_verification"})
REVIEWER_LEGACY_ROLES = frozenset({"reviewer", "verifier", "auditor"})
_OUTPUT_LIMIT = 2000


def _text(value: Any) -> str:
    return str(value or "").strip()


def _truncate(value: Any, *, limit: int = _OUTPUT_LIMIT) -> str:
    text = str(value or "")
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _acceptance_criteria(task: Any) -> list[str]:
    if task is None:
        return []
    acceptance = getattr(task, "acceptance", None) or {}
    if not isinstance(acceptance, dict):
        return [_text(acceptance)] if _text(acceptance) else []

    values: list[str] = []
    for key in ("criteria", "done_criteria", "exit_criteria"):
        raw = acceptance.get(key)
        if isinstance(raw, str):
            values.append(raw)
        elif isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
            values.extend(str(item) for item in raw)

    seen: set[str] = set()
    criteria: list[str] = []
    for item in values:
        normalized = _text(item)
        if normalized and normalized not in seen:
            seen.add(normalized)
            criteria.append(normalized)
    return criteria


def _file_snapshot(root: str | None, paths: Sequence[str]) -> dict[str, str]:
    if not root:
        return {}
    base = Path(root).expanduser().resolve()
    snapshot: dict[str, str] = {}
    for raw_path in paths:
        rel = _text(raw_path).replace("\\", "/").strip("/")
        if not rel or rel.startswith("../") or "/../" in rel:
            continue
        candidate = (base / rel).resolve(strict=False)
        try:
            candidate.relative_to(base)
        except ValueError:
            continue
        if candidate.is_file():
            snapshot[rel] = _sha256_file(candidate)
    return snapshot


def _tool_record(call: Any) -> dict[str, Any]:
    return {
        "call_id": call.call_id,
        "tool": call.tool_name,
        "status": call.status,
        "exit_code": call.exit_code,
        "duration_ms": call.duration_ms,
        "error": _truncate(call.error),
        "summary": _truncate(call.result_text or call.stdout or call.stderr),
        "attachment_path": call.attachment_path,
    }


def _test_result(call: Any) -> dict[str, Any]:
    args = call.args or {}
    failed_status = call.status in {"error", "denied"} or call.exit_code == 1
    passed = call.status == "success" and not failed_status
    return {
        "command": _text(args.get("command")) or call.tool_name,
        "status": "passed" if passed else "failed",
        "exit_code": call.exit_code,
        "duration_ms": call.duration_ms,
        "summary": _truncate(call.result_text or call.stdout or call.stderr),
        "error": _truncate(call.error),
    }


class RoundEvidenceCollector:
    """Repository-backed evidence collector for one completed Worker turn."""

    def __init__(self, repo: Any):
        self.repo = repo

    def is_worker_turn(self, *, turn: Any, member_role: str | None) -> bool:
        session = self.repo.sessions.get(turn.session_id)
        profile = None
        if session and session.agent_id:
            profile = self.repo.agents.get(session.agent_id)
        if profile is not None and profile.execution_mode == AGENT_MODE_CHAT_REVIEWER:
            return False
        if _text(member_role).lower() in REVIEWER_LEGACY_ROLES:
            return False
        return True

    def collect(
        self,
        *,
        group: Any,
        turn: Any,
        output: str,
        member_role: str | None = None,
        baseline_snapshot: Mapping[str, Any] | None = None,
    ) -> RoundEvidence | None:
        """Return frozen evidence for a Worker turn; ``None`` for reviewer turns."""
        if not self.is_worker_turn(turn=turn, member_role=member_role):
            return None

        task = self.repo.tasks.get(turn.task_id or group.task_id)
        tool_calls = self.repo.tool_calls.list_by_turn(turn.id)
        file_writes = self.repo.groups.file_writes_for_turn(group.id, turn.id)
        changed_files = sorted({
            _text(item["path"]) for item in file_writes if _text(item.get("path"))
        })

        tool_records = [_tool_record(call) for call in tool_calls]
        test_results = [
            _test_result(call) for call in tool_calls if call.tool_name in TEST_TOOL_NAMES
        ]
        final_snapshot = _file_snapshot(group.workspace_path, changed_files)

        objective = (
            _text(group.objective)
            or (_text(task.goal) if task is not None else "")
            or (_text(task.title) if task is not None else "")
        )
        task_id = _text(turn.task_id or group.task_id or "")

        return build_round_evidence(
            group_id=group.id,
            task_id=task_id,
            round_no=int(getattr(group, "round_no", 0) or 0),
            objective=objective,
            worker_reply=output,
            baseline_snapshot=dict(baseline_snapshot or {}),
            final_snapshot=final_snapshot,
            diff="",
            changed_files=changed_files,
            tool_records=tool_records,
            test_results=test_results,
            acceptance_criteria=_acceptance_criteria(task),
            worker_session_id=turn.session_id,
            worker_turn_id=turn.id,
        )
