from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class TurnRequest:
    text: str
    trigger: str
    collaboration_id: str | None = None
    delivery_id: str | None = None
    delivery_attempt: int | None = None
    source_turn_id: str | None = None
    causation_id: str | None = None
    subscription_id: str | None = None
    inbox_event_ids: tuple[str, ...] = ()
    chain_depth: int = 0
    trace_id: str | None = None
    correlation_id: str | None = None
    root_turn_id: str | None = None
    canvas_refs: list[dict[str, Any]] | None = None
