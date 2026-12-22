"""Runtime-owned execution identity for one worker turn.

The identity is derived by the execution pipeline from durable turn/delivery/
gate state and exposed through ``SessionDeps`` and a context variable.  Tools and
stage services must treat model-supplied identity fields as untrusted input.

This is intentionally a value object, not a new registry or scheduler.  It makes
the existing ``sessions.agent_id`` / ``turns`` / ``deliveries.causation_id`` /
stage revision relationship explicit until a dedicated assignment lifecycle is
introduced.
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class ExecutionIdentity:
    agent_id: str
    session_id: str
    run_id: str
    task_id: str | None
    stage_id: str | None
    assignment_id: str | None
    attempt_id: str
    turn_id: str
    revision: int | None
    policy_hash: str
    delivery_attempt: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


_CURRENT_IDENTITY: ContextVar[ExecutionIdentity | None] = ContextVar(
    "aw_execution_identity", default=None,
)


def current_execution_identity() -> ExecutionIdentity | None:
    return _CURRENT_IDENTITY.get()


def bind_execution_identity(identity: ExecutionIdentity) -> Token[ExecutionIdentity | None]:
    return _CURRENT_IDENTITY.set(identity)


def reset_execution_identity(token: Token[ExecutionIdentity | None] | None = None) -> None:
    if token is None:
        _CURRENT_IDENTITY.set(None)
    else:
        _CURRENT_IDENTITY.reset(token)


def clear_execution_identity() -> None:
    _CURRENT_IDENTITY.set(None)


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def activate_turn_identity(
    *,
    repo: Any,
    turn: Any,
    request: Any | None = None,
    session: Any,
    policy_hash: str,
    task_id: str | None = None,
    stage: dict[str, Any] | None = None,
    gate_role: str | None = None,
) -> tuple[ExecutionIdentity, Token[ExecutionIdentity | None]]:
    """Resolve, persist, and bind the identity for the current pipeline turn."""

    delivery = None
    delivery_id = _clean(getattr(request, "delivery_id", None)) or _clean(
        getattr(turn, "source_delivery_id", None)
    )
    if delivery_id:
        delivery = repo.deliveries.get(delivery_id)

    identity = derive_execution_identity(
        session=session,
        turn=turn,
        policy_hash=policy_hash,
        task_id=task_id,
        stage=stage,
        gate_role=gate_role,
        assignment_hint=(
            getattr(request, "causation_id", None)
            or getattr(request, "delivery_id", None)
        ),
        delivery_attempt=getattr(delivery, "attempt_count", None),
    )
    repo.turns.set_execution_context(turn.id, identity.to_dict())
    return identity, bind_execution_identity(identity)


def derive_execution_identity(
    *,
    session: Any,
    turn: Any,
    policy_hash: str,
    task_id: str | None = None,
    stage: dict[str, Any] | None = None,
    gate_role: str | None = None,
    assignment_hint: str | None = None,
    delivery_attempt: int | None = None,
) -> ExecutionIdentity:
    """Build the trusted identity snapshot for a turn.

    ``assignment_hint`` is normally a durable causation/delivery id.  The
    deterministic gate fallback only identifies the target gate revision; it is
    not a timeout/reassignment token and must not be used to claim that an
    assignment lease exists.
    """

    session_id = _clean(getattr(session, "id", None)) or _clean(getattr(turn, "session_id", None)) or ""
    turn_id = _clean(getattr(turn, "id", None)) or ""
    resolved_task_id = _clean(task_id or getattr(turn, "task_id", None))
    stage_id = _clean((stage or {}).get("stage_id"))
    revision_raw = (stage or {}).get("current_revision", (stage or {}).get("revision"))
    revision: int | None
    try:
        revision = int(revision_raw) if revision_raw is not None else None
    except (TypeError, ValueError):
        revision = None

    assignment_id = _clean(
        assignment_hint
        or getattr(turn, "causation_id", None)
        or getattr(turn, "source_delivery_id", None)
    )
    if assignment_id is None and resolved_task_id and stage_id and gate_role and revision is not None:
        assignment_id = f"gate:{resolved_task_id}:{stage_id}:{gate_role}:r{revision}"

    try:
        attempt_no = max(0, int(delivery_attempt or 0))
    except (TypeError, ValueError):
        attempt_no = 0

    return ExecutionIdentity(
        agent_id=_clean(getattr(session, "agent_id", None)) or session_id,
        session_id=session_id,
        run_id=turn_id,
        task_id=resolved_task_id,
        stage_id=stage_id,
        assignment_id=assignment_id,
        # A SessionWorker turn is one concrete execution attempt.  Delivery
        # attempt_count additionally records redelivery attempts.
        attempt_id=turn_id,
        turn_id=turn_id,
        revision=revision,
        policy_hash=str(policy_hash or ""),
        delivery_attempt=attempt_no,
    )
