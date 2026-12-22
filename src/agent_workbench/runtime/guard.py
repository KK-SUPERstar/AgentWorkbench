"""Execution Guard (H1, module B).

Detects repeated tool fingerprints, stuck loops, and step overruns, and
stores per-turn checkpoints. The guard is a plain object: it receives a
`Database` (or repository) and an injectable clock, and does **not** depend
on `SessionWorker`, the adapter layer, or the UI.

Design notes
------------
- Thresholds are conservative and configurable; `enabled=False` is an
  explicit rollback switch that lets every decision pass through.
- Read-only tools are guarded too: re-reading the same file with an unchanged
  result still wastes a turn and budget.
- Every block is persisted to `harness_guard_events`; state snapshots are
  redacted before persistence and capped at 64 KB.
- Persistence is the only external dependency; the decision logic itself is
  synchronous and testable in isolation.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from agent_workbench.domain.entities import utc_now
from agent_workbench.storage.database import Database
from agent_workbench.utils.ids import new_id
from agent_workbench.utils.redact import redact_obj


# Args stripped before fingerprinting because they are per-call volatile and
# do not reflect the *intent* of the call. Volatile values must not make two
# otherwise identical calls look different, nor should two changed calls look
# the same.
_VOLATILE_ARG_KEYS = {
    "timestamp", "time", "now", "nonce", "uuid", "uuid4", "request_id",
    "call_id", "run_id", "token", "cache_buster", "ms", "epoch",
}

# Rough 64 KB cap for checkpoint state JSON; oversize snapshots are truncated
# and marked `truncated` rather than dropped silently.
_CHECKPOINT_MAX_BYTES = 64 * 1024

_SIDE_EFFECT_KINDS = {"read", "write", "command", "unknown"}


def _coerce_int(value: Any, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number >= 0 else default


@dataclass(slots=True)
class GuardConfig:
    enabled: bool = True
    checkpoints_enabled: bool = True
    # Kept in the persisted settings contract for backward compatibility.
    # Total tool count is intentionally unlimited: broad source reviews can
    # legitimately require hundreds of distinct reads/searches.
    max_steps: int = 0
    repeat_tool_threshold: int = 3
    no_progress_turns: int = 0
    repeat_window: int = 12

    @classmethod
    def from_params(cls, params: dict[str, Any] | None) -> "GuardConfig":
        """Build from a params dict under the `guard` key (legacy injection)."""
        guard_params: dict[str, Any] = {}
        if isinstance(params, dict):
            raw = params.get("guard")
            if isinstance(raw, dict):
                guard_params = raw
        return cls.from_settings(guard_params)

    @classmethod
    def from_settings(cls, settings: dict[str, Any] | None) -> "GuardConfig":
        """Build from the service-layer guard settings dict (H1 §7).

        Missing/illegal values fall back to defaults; ``enabled: false`` is
        the explicit rollback switch that lets every decision pass through.
        """
        raw = settings or {}
        return cls(
            enabled=bool(raw.get("enabled", True)),
            checkpoints_enabled=bool(raw.get("checkpoints_enabled", True)),
            max_steps=_coerce_int(raw.get("max_steps"), 0),
            repeat_tool_threshold=max(1, _coerce_int(raw.get("repeat_tool_threshold"), 3)),
            no_progress_turns=_coerce_int(raw.get("no_progress_turns"), 0),
            repeat_window=max(1, _coerce_int(raw.get("repeat_window"), 12)),
        )


@dataclass(slots=True)
class GuardDecision:
    allowed: bool
    reason: str
    kind: str  # allow | repeat_blocked (legacy values remain readable)
    count: int
    message_zh: str
    # Kept for compatibility with persisted guard decisions.
    fatal: bool = True


def _canonical_args(args: dict[str, Any]) -> str:
    """Canonical JSON for fingerprinting: sorted keys, compact separators."""
    cleaned: dict[str, Any] = {}
    for key, value in (args or {}).items():
        if not isinstance(key, str) or key.lower() in _VOLATILE_ARG_KEYS:
            continue
        cleaned[key] = value
    return json.dumps(cleaned, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@dataclass(slots=True)
class _FingerprintState:
    fingerprint: str
    tool_name: str
    occurrences: list[float] = field(default_factory=list)
    progressed_last: bool = True
    consecutive_no_progress: int = 0
    # A04：内容证据。request_key 是"请求读什么"（路径 + 范围/符号），
    # content_digest 是"实际读到了什么"。只有两者都没变才算重复读取。
    request_key: str | None = None
    content_digest: str | None = None
    same_content_streak: int = 0


class ExecutionGuard:
    """Per-turn execution guard. One instance per running turn/worker."""

    def __init__(
        self,
        db: Database,
        *,
        config: GuardConfig | None = None,
        session_id: str | None = None,
        turn_id: str | None = None,
        clock: Callable[[], float] | None = None,
    ):
        self.db = db
        self.config = config or GuardConfig()
        self.session_id = session_id
        self.turn_id = turn_id
        self._clock = clock or time.monotonic
        self._steps = 0
        self._progress_streak = 0  # consecutive turns with no progress
        self._fingerprints: dict[str, _FingerprintState] = {}
        self._last_fingerprint: str | None = None

    # -- fingerprinting -----------------------------------------------------

    @staticmethod
    def tool_fingerprint(tool_name: str, args: dict[str, Any]) -> str:
        payload = f"{tool_name}\x1f{_canonical_args(args)}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    # -- A04: content evidence ----------------------------------------------

    @staticmethod
    def read_request_key(tool_name: str, args: dict[str, Any]) -> str | None:
        """归一化的"读取目标"：路径 + 范围/符号。

        不同文件、不同段落、不同符号都得到不同 key，因此分段阅读与多文件
        扫描不会被误判为重复读取。
        """
        if tool_name not in {"read_file", "read_symbol"}:
            return None
        clean = {
            key: value
            for key, value in (args or {}).items()
            if isinstance(key, str) and key.lower() not in _VOLATILE_ARG_KEYS
        }
        return f"{tool_name}\x1f" + json.dumps(
            clean, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        )

    @staticmethod
    def content_digest(text: str | None) -> str | None:
        """读取结果的内容摘要；内容变了摘要就变，视为获得了新证据。"""
        if text is None:
            return None
        return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()

    # -- public decision API ----------------------------------------------

    def before_tool(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        side_effect: str = "unknown",
    ) -> GuardDecision:
        if side_effect not in _SIDE_EFFECT_KINDS:
            side_effect = "unknown"

        # Rollback switch: disabled guard passes everything through.
        if not self.config.enabled:
            return GuardDecision(True, "guard disabled", "allow", 0, "守护已关闭，直接放行。")

        self._steps += 1
        fingerprint = self.tool_fingerprint(tool_name, args)
        self._last_fingerprint = fingerprint

        state = self._fingerprints.setdefault(
            fingerprint,
            _FingerprintState(fingerprint=fingerprint, tool_name=tool_name),
        )
        now = self._clock()
        # Keep only occurrences inside the configured rolling window.
        window = max(1, self.config.repeat_window)
        state.occurrences = [t for t in state.occurrences if now - t <= window]
        state.occurrences.append(now)
        count = len(state.occurrences)

        # Only repeated reads of the same file/symbol are blocked. A broad
        # review may legitimately issue many distinct tools without changing
        # the workspace, so total steps and generic "no progress" streaks are
        # deliberately not execution limits.
        threshold = self.config.repeat_tool_threshold
        repeated_read = tool_name in {"read_file", "read_symbol"}
        # A04：两条独立判据——
        # 1) 内容证据：同一读取目标 + 同一内容摘要连续出现 threshold 次；
        # 2) 兼容旧行为：同一指纹在窗口内重复且上一次没有进展（仅在还没有
        #    内容证据时生效，否则"文件已修改"会被旧规则误杀）。
        # 文件被修改（摘要变化）或换段/换文件（request_key 变化）都会重置计数。
        evidence_active = state.request_key is not None or state.content_digest is not None
        same_content_block = repeated_read and state.same_content_streak >= threshold
        legacy_block = (
            repeated_read and not evidence_active
            and count >= threshold and not state.progressed_last
        )
        if repeated_read and (same_content_block or legacy_block):
            decision = GuardDecision(
                False, "repeated fingerprint without progress", "repeat_blocked", count,
                self._repeat_message(side_effect, tool_name, count),
            )
            self._record_event(decision, tool_name, fingerprint, side_effect)
            return decision

        return GuardDecision(True, "allowed", "allow", count, "放行。")

    def note_tool_result(
        self,
        fingerprint: str,
        *,
        progressed: bool,
        summary: str | None = None,
        request_key: str | None = None,
        content_digest: str | None = None,
    ) -> None:
        state = self._fingerprints.get(fingerprint)
        if state is None:
            state = _FingerprintState(fingerprint=fingerprint, tool_name="")
            self._fingerprints[fingerprint] = state

        if request_key is None and content_digest is None:
            # 兼容旧调用：只给 progressed 时沿用原来的"有无进展"语义。
            state.progressed_last = bool(progressed)
            if progressed:
                self._progress_streak = 0
                state.consecutive_no_progress = 0
            else:
                self._progress_streak += 1
                state.consecutive_no_progress += 1
            return

        same_content = (
            request_key is not None
            and request_key == state.request_key
            and content_digest is not None
            and content_digest == state.content_digest
        )
        state.request_key = request_key
        state.content_digest = content_digest
        if same_content:
            state.same_content_streak += 1
            state.progressed_last = False
            state.consecutive_no_progress += 1
            self._progress_streak += 1
        else:
            # 新文件 / 新范围 / 内容更新 = 获得了新证据。
            state.same_content_streak = 1 if content_digest is not None else 0
            state.progressed_last = True
            state.consecutive_no_progress = 0
            self._progress_streak = 0

    def note_turn_progress(self, progressed: bool, *, summary: str | None = None) -> None:
        if progressed:
            self._progress_streak = 0
        else:
            self._progress_streak += 1

    # -- checkpoints -------------------------------------------------------

    def write_checkpoint(
        self,
        session_id: str,
        turn_id: str | None,
        step: int,
        state: dict[str, Any],
    ) -> str:
        if not self.config.checkpoints_enabled:
            return ""
        redacted = redact_obj(state)
        serialized = json.dumps(redacted, ensure_ascii=False, separators=(",", ":"))
        truncated = False
        encoded = serialized.encode("utf-8")
        if len(encoded) > _CHECKPOINT_MAX_BYTES:
            encoded = encoded[:_CHECKPOINT_MAX_BYTES]
            # Keep a valid JSON-ish envelope; the payload body is cut and
            # flagged so readers know state is incomplete.
            serialized = json.dumps(
                {"truncated": True, "state": redact_obj({"raw_bytes": len(encoded)})},
                ensure_ascii=False,
            )
            truncated = True
        checkpoint_id = new_id("hcp")
        detail: dict[str, Any] = {"truncated": truncated}
        self.db.execute(
            """
            INSERT INTO harness_checkpoints(id, session_id, turn_id, step, state_json, at)
            VALUES (?,?,?,?,?,?)
            """,
            (checkpoint_id, session_id, turn_id, int(step), serialized, utc_now()),
        )
        # The truncation marker lives with the row via a side record only when
        # needed; keep the checkpoint row itself self-describing in state_json.
        if truncated:
            self._record_event(
                GuardDecision(True, "checkpoint truncated", "allow", 1, ""),
                tool_name="checkpoint",
                fingerprint=checkpoint_id,
                side_effect="unknown",
                detail=detail,
            )
        return checkpoint_id

    def latest_checkpoint(self, session_id: str, turn_id: str | None) -> dict[str, Any] | None:
        row = self.db.query_one(
            """
            SELECT id, session_id, turn_id, step, state_json, at
            FROM harness_checkpoints
            WHERE session_id=? AND (turn_id IS ? OR turn_id=?)
            ORDER BY step DESC, at DESC LIMIT 1
            """,
            (session_id, turn_id, turn_id),
        )
        if row is None:
            return None
        try:
            state = json.loads(row["state_json"])
        except (TypeError, ValueError):
            state = {}
        return {
            "id": row["id"],
            "session_id": row["session_id"],
            "turn_id": row["turn_id"],
            "step": int(row["step"]),
            "state": state,
            "at": row["at"],
        }

    def clear_checkpoints(self, session_id: str, turn_id: str | None) -> int:
        return self.db.execute_count(
            "DELETE FROM harness_checkpoints WHERE session_id=? AND (turn_id IS ? OR turn_id=?)",
            (session_id, turn_id, turn_id),
        )

    # -- persistence helpers -----------------------------------------------

    def _repeat_message(self, side_effect: str, tool_name: str, count: int) -> str:
        if side_effect == "read":
            return (
                f"已重复读取同一对象 {count} 次且结果未变化（{tool_name}）；"
                "避免重复读取代价，先核对已有结论或换用新的取证角度。"
            )
        return (
            f"同一操作已重复 {count} 次且结果无进展（{tool_name}）；"
            "疑似在原地循环，已暂停以避免继续浪费额度。"
        )

    def _record_event(
        self,
        decision: GuardDecision,
        tool_name: str,
        fingerprint: str,
        side_effect: str,
        *,
        detail: dict[str, Any] | None = None,
    ) -> None:
        payload = redact_obj({
            "reason": decision.reason,
            "side_effect": side_effect,
            "steps": self._steps,
            **(detail or {}),
        })
        self.db.execute(
            """
            INSERT INTO harness_guard_events(
                id, session_id, turn_id, kind, tool_name, fingerprint,
                count, detail_json, at
            ) VALUES (?,?,?,?,?,?,?,?,?)
            """,
            (
                new_id("hge"), self.session_id, self.turn_id, decision.kind,
                tool_name, fingerprint, int(decision.count),
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                utc_now(),
            ),
        )
