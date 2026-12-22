"""Storage for double-layer task planning + event-sourced stage synchronization (migration 31).

All SQL for the planning/stage subsystem lives here so runtime/application code
stays free of direct database calls (architecture boundary gate).
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from agent_workbench.domain.entities import utc_now
from agent_workbench.storage.database import Database
from agent_workbench.utils.ids import new_id


def _dumps(value: Any) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False, separators=(",", ":"))


def _loads(raw: Any, default: Any) -> Any:
    if raw in (None, ""):
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


def _plan_event(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "event_id": row["event_id"],
        "task_id": row["task_id"],
        "seq": int(row["seq"]),
        "kind": row["kind"],
        "source": row["source"],
        "actor": row["actor"],
        "correlation_id": row["correlation_id"],
        "caused_by": row["caused_by"],
        "payload": _loads(row["payload_json"], {}),
        "created_at": row["created_at"],
    }


def _baseline(row: sqlite3.Row) -> dict[str, Any]:
    keys = row.keys()
    return {
        "id": row["id"],
        "task_id": row["task_id"],
        "version": int(row["version"]),
        "items": _loads(row["items_json"], []),
        "created_by": row["created_by"],
        "created_at": row["created_at"],
        "locked": bool(row["locked"]),
        "is_current": bool(row["is_current"]),
        "source": row["source"] if "source" in keys else "human",
        "approval_status": row["approval_status"] if "approval_status" in keys else "approved",
        "approved_by": row["approved_by"] if "approved_by" in keys else "",
    }


def _plan_item(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "task_id": row["task_id"],
        "baseline_id": row["baseline_id"],
        "baseline_item_id": row["baseline_item_id"],
        "title": row["title"],
        "criteria": row["criteria"],
        "status": row["status"],
        "source": row["source"],
        "parent_item_id": row["parent_item_id"],
        "parent_revision": int(row["parent_revision"]),
        "revision": int(row["revision"]),
        "approval_status": row["approval_status"],
        "reason": row["reason"],
        "patch": _loads(row["patch_json"], {}),
        "superseded_by": row["superseded_by"],
        "locked": bool(row["locked"]),
        "seq": int(row["seq"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _stage_event(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "event_id": row["event_id"],
        "stream_id": row["stream_id"],
        "seq": int(row["seq"]),
        "kind": row["kind"],
        "actor_session_id": row["actor_session_id"],
        "actor_source": row["actor_source"],
        "correlation_id": row["correlation_id"],
        "caused_by": row["caused_by"],
        "revision": row["revision"],
        "turn_id": row["turn_id"] if "turn_id" in row.keys() else None,
        "assignment_id": row["assignment_id"] if "assignment_id" in row.keys() else None,
        "attempt_id": row["attempt_id"] if "attempt_id" in row.keys() else None,
        "policy_hash": row["policy_hash"] if "policy_hash" in row.keys() else None,
        "payload": _loads(row["payload_json"], {}),
        "created_at": row["created_at"],
    }


def _projection(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "stage_id": row["stage_id"],
        "task_id": row["task_id"],
        "plan_item_id": row["plan_item_id"],
        "seq": int(row["seq"]),
        "title": row["title"],
        "status": row["status"],
        "attempt": int(row["attempt"]),
        "reject_count": int(row["reject_count"]),
        "max_rework": int(row["max_rework"]),
        "max_reject": int(row["max_reject"]),
        "current_revision": int(row["current_revision"]),
        "producer_session_id": row["producer_session_id"],
        "reviewer_session_id": row["reviewer_session_id"],
        "verifier_session_id": (
            row["verifier_session_id"] if "verifier_session_id" in row.keys() else None
        ),
        "exit_criteria": _loads(row["exit_criteria_json"], []),
        "depends_on": _loads(row["depends_on_json"], []),
        "baseline_paths": _loads(row["baseline_paths_json"], []),
        "baseline_commit": row["baseline_commit"],
        "rollback_to_stage_id": row["rollback_to_stage_id"],
        "updated_at": row["updated_at"],
    }


def _verification_report(row: sqlite3.Row) -> dict[str, Any]:
    report_body = _loads(row["report_json"], {})
    return {
        "id": row["id"],
        "task_id": row["task_id"],
        "stage_id": row["stage_id"],
        "revision": int(row["revision"]),
        "gate_role": (row["gate_role"] if "gate_role" in row.keys() else "verifier"),
        "decision": row["decision"],
        "requested_decision": row["requested_decision"],
        "objective_passed": bool(row["objective_passed"]),
        "summary": row["summary"],
        "checks": _loads(row["checks_json"], []),
        "suggestions": _loads(row["suggestions_json"], []),
        "replay": _loads(row["replay_json"], {}),
        "report": report_body,
        "causal_consistency": (report_body or {}).get("causal_consistency") or {},
        "causal_passed": bool((report_body or {}).get("causal_passed")),
        "actor_session_id": row["actor_session_id"],
        "created_at": row["created_at"],
    }


class TaskPlanningRepository:
    def __init__(self, db: Database):
        self.db = db

    # -- plan events -------------------------------------------------------
    def append_plan_event(
        self,
        conn: sqlite3.Connection,
        *,
        task_id: str,
        kind: str,
        source: str,
        actor: str = "",
        correlation_id: str | None = None,
        caused_by: str | None = None,
        payload: dict[str, Any] | None = None,
        event_id: str | None = None,
    ) -> dict[str, Any]:
        if source not in ("human", "agent", "system"):
            raise ValueError(f"未知规划事件来源：{source}")
        seq = int(conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM plan_events WHERE task_id=?", (task_id,),
        ).fetchone()[0])
        eid = event_id or new_id("pevt")
        now = utc_now()
        row_id = new_id("pe")
        conn.execute(
            """
            INSERT INTO plan_events(
                id, event_id, task_id, seq, kind, source, actor,
                correlation_id, caused_by, payload_json, created_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                row_id, eid, task_id, seq, kind, source, actor or "",
                correlation_id, caused_by, _dumps(payload or {}), now,
            ),
        )
        return {
            "id": row_id, "event_id": eid, "task_id": task_id, "seq": seq,
            "kind": kind, "source": source, "actor": actor or "",
            "correlation_id": correlation_id, "caused_by": caused_by,
            "payload": payload or {}, "created_at": now,
        }

    def list_plan_events(self, task_id: str, *, limit: int = 500, ascending: bool = True) -> list[dict[str, Any]]:
        order = "ASC" if ascending else "DESC"
        rows = self.db.query(
            f"SELECT * FROM plan_events WHERE task_id=? ORDER BY seq {order} LIMIT ?",
            (task_id, int(limit)),
        )
        return [_plan_event(r) for r in rows]

    # -- baselines ---------------------------------------------------------
    def current_baseline(self, task_id: str) -> dict[str, Any] | None:
        row = self.db.query_one(
            "SELECT * FROM plan_baselines WHERE task_id=? AND is_current=1 ORDER BY version DESC LIMIT 1",
            (task_id,),
        )
        return _baseline(row) if row is not None else None

    def get_baseline(self, baseline_id: str) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM plan_baselines WHERE id=?", (baseline_id,))
        return _baseline(row) if row is not None else None

    def list_baselines(self, task_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM plan_baselines WHERE task_id=? ORDER BY version DESC", (task_id,),
        )
        return [_baseline(r) for r in rows]

    def create_baseline(
        self,
        conn: sqlite3.Connection,
        *,
        task_id: str,
        items: list[dict[str, Any]],
        created_by: str,
        locked: bool = False,
        source: str = "human",
        approval_status: str = "approved",
        approved_by: str = "",
    ) -> dict[str, Any]:
        version = int(conn.execute(
            "SELECT COALESCE(MAX(version), 0) + 1 FROM plan_baselines WHERE task_id=?", (task_id,),
        ).fetchone()[0])
        conn.execute("UPDATE plan_baselines SET is_current=0 WHERE task_id=?", (task_id,))
        bid = new_id("pbl")
        now = utc_now()
        conn.execute(
            """
            INSERT INTO plan_baselines(
                id, task_id, version, items_json, created_by, created_at, locked, is_current,
                source, approval_status, approved_by
            ) VALUES (?,?,?,?,?,?,?,1,?,?,?)
            """,
            (
                bid, task_id, version, _dumps(items), created_by, now, 1 if locked else 0,
                source, approval_status, approved_by,
            ),
        )
        return {
            "id": bid, "task_id": task_id, "version": version, "items": items,
            "created_by": created_by, "created_at": now, "locked": bool(locked),
            "is_current": True, "source": source, "approval_status": approval_status,
            "approved_by": approved_by,
        }

    def decide_baseline_conn(
        self,
        conn: sqlite3.Connection,
        task_id: str,
        baseline_id: str,
        *,
        approval_status: str,
        approved_by: str = "",
        locked: bool | None = None,
    ) -> None:
        """Update approval metadata (allowed) without touching immutable baseline content."""
        if approval_status not in ("approved", "pending_approval", "rejected"):
            raise ValueError(f"未知基线审批状态：{approval_status}")
        if locked is None:
            conn.execute(
                "UPDATE plan_baselines SET approval_status=?, approved_by=? WHERE task_id=? AND id=?",
                (approval_status, approved_by, task_id, baseline_id),
            )
        else:
            conn.execute(
                "UPDATE plan_baselines SET approval_status=?, approved_by=?, locked=? WHERE task_id=? AND id=?",
                (approval_status, approved_by, 1 if locked else 0, task_id, baseline_id),
            )
        item_locked = approval_status == "approved"
        if locked is not None:
            item_locked = bool(locked)
        elif approval_status == "approved":
            item_locked = True
        conn.execute(
            """
            UPDATE plan_items SET approval_status=?, locked=?, updated_at=?
            WHERE task_id=? AND baseline_id=? AND superseded_by IS NULL
            """,
            (approval_status, 1 if item_locked else 0, utc_now(), task_id, baseline_id),
        )

    def set_baseline_locked(self, task_id: str, locked: bool, *, item_id: str | None = None) -> int:
        now = utc_now()
        with self.db.transaction() as conn:
            if item_id:
                cur = conn.execute(
                    "UPDATE plan_items SET locked=?, updated_at=? WHERE task_id=? AND id=?",
                    (1 if locked else 0, now, task_id, item_id),
                )
                return int(cur.rowcount or 0)
            cur = conn.execute(
                "UPDATE plan_baselines SET locked=? WHERE task_id=? AND is_current=1",
                (1 if locked else 0, task_id),
            )
            current = conn.execute(
                "SELECT id FROM plan_baselines WHERE task_id=? AND is_current=1 LIMIT 1", (task_id,),
            ).fetchone()
            if current is not None:
                conn.execute(
                    """
                    UPDATE plan_items SET locked=?, updated_at=?
                    WHERE task_id=? AND baseline_id=? AND superseded_by IS NULL
                    """,
                    (1 if locked else 0, now, task_id, current["id"]),
                )
            conn.execute(
                "UPDATE plan_items SET locked=?, updated_at=? WHERE task_id=? AND source='human' AND superseded_by IS NULL",
                (1 if locked else 0, now, task_id),
            )
            return int(cur.rowcount or 0)

    def baseline_locked(self, task_id: str) -> bool:
        row = self.db.query_one(
            "SELECT locked FROM plan_baselines WHERE task_id=? AND is_current=1", (task_id,),
        )
        return bool(row and row["locked"])

    # -- plan items --------------------------------------------------------
    def list_plan_items(self, task_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM plan_items WHERE task_id=? ORDER BY seq ASC, created_at ASC, rowid ASC",
            (task_id,),
        )
        return [_plan_item(r) for r in rows]

    def get_plan_item(self, task_id: str, item_id: str) -> dict[str, Any] | None:
        row = self.db.query_one(
            "SELECT * FROM plan_items WHERE task_id=? AND id=?", (task_id, item_id),
        )
        return _plan_item(row) if row is not None else None

    def next_item_seq(self, conn: sqlite3.Connection, task_id: str) -> int:
        return int(conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM plan_items WHERE task_id=?", (task_id,),
        ).fetchone()[0])

    def insert_plan_item(self, conn: sqlite3.Connection, item: dict[str, Any]) -> dict[str, Any]:
        now = item.get("created_at") or utc_now()
        record = {
            "id": item.get("id") or new_id("pit"),
            "task_id": item["task_id"],
            "baseline_id": item.get("baseline_id"),
            "baseline_item_id": item.get("baseline_item_id"),
            "title": item.get("title", ""),
            "criteria": item.get("criteria", ""),
            "status": item.get("status", "pending"),
            "source": item.get("source", "human"),
            "parent_item_id": item.get("parent_item_id"),
            "parent_revision": int(item.get("parent_revision", 0)),
            "revision": int(item.get("revision", 1)),
            "approval_status": item.get("approval_status", "approved"),
            "reason": item.get("reason", ""),
            "patch": item.get("patch") or {},
            "superseded_by": item.get("superseded_by"),
            "locked": 1 if item.get("locked") else 0,
            "seq": int(item.get("seq") or self.next_item_seq(conn, item["task_id"])),
            "created_at": now,
            "updated_at": now,
        }
        conn.execute(
            """
            INSERT INTO plan_items(
                id, task_id, baseline_id, baseline_item_id, title, criteria, status,
                source, parent_item_id, parent_revision, revision, approval_status,
                reason, patch_json, superseded_by, locked, seq, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                record["id"], record["task_id"], record["baseline_id"], record["baseline_item_id"],
                record["title"], record["criteria"], record["status"], record["source"],
                record["parent_item_id"], record["parent_revision"], record["revision"],
                record["approval_status"], record["reason"], _dumps(record["patch"]),
                record["superseded_by"], record["locked"], record["seq"],
                record["created_at"], record["updated_at"],
            ),
        )
        return record

    def update_plan_item(self, conn: sqlite3.Connection, item_id: str, **fields: Any) -> None:
        allowed = {
            "baseline_id", "baseline_item_id", "title", "criteria", "status", "source",
            "parent_item_id", "parent_revision", "revision", "approval_status", "reason",
            "patch_json", "superseded_by", "locked", "seq",
        }
        sets: list[str] = []
        params: list[Any] = []
        for key, value in fields.items():
            if key not in allowed:
                raise ValueError(f"不允许更新字段：{key}")
            sets.append(f"{key}=?")
            params.append(value)
        if not sets:
            return
        sets.append("updated_at=?")
        params.append(utc_now())
        params.append(item_id)
        conn.execute(f"UPDATE plan_items SET {', '.join(sets)} WHERE id=?", params)

    def update_item_status(self, conn: sqlite3.Connection, item_id: str, status: str) -> None:
        conn.execute(
            "UPDATE plan_items SET status=?, updated_at=? WHERE id=?",
            (status, utc_now(), item_id),
        )

    # -- streams -----------------------------------------------------------
    def stream_version(self, conn: sqlite3.Connection, stream_id: str) -> int:
        row = conn.execute(
            "SELECT version FROM stream_versions WHERE stream_id=?", (stream_id,),
        ).fetchone()
        return int(row["version"]) if row is not None else 0

    def set_stream_version(self, conn: sqlite3.Connection, stream_id: str, version: int) -> None:
        conn.execute(
            """
            INSERT INTO stream_versions(stream_id, version) VALUES (?,?)
            ON CONFLICT(stream_id) DO UPDATE SET version=excluded.version
            """,
            (stream_id, int(version)),
        )

    def find_stage_event(self, event_id: str) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM stage_events WHERE event_id=?", (event_id,))
        return _stage_event(row) if row is not None else None

    def find_stage_event_conn(self, conn: sqlite3.Connection, event_id: str) -> dict[str, Any] | None:
        row = conn.execute("SELECT * FROM stage_events WHERE event_id=?", (event_id,)).fetchone()
        return _stage_event(row) if row is not None else None

    def list_stage_events(
        self,
        task_id: str,
        *,
        limit: int = 500,
        ascending: bool = True,
        correlation_id: str | None = None,
    ) -> list[dict[str, Any]]:
        stream_id = f"task-{task_id}"
        order = "ASC" if ascending else "DESC"
        if correlation_id:
            rows = self.db.query(
                f"SELECT * FROM stage_events WHERE stream_id=? AND correlation_id=? ORDER BY seq {order} LIMIT ?",
                (stream_id, correlation_id, int(limit)),
            )
        else:
            rows = self.db.query(
                f"SELECT * FROM stage_events WHERE stream_id=? ORDER BY seq {order} LIMIT ?",
                (stream_id, int(limit)),
            )
        return [_stage_event(r) for r in rows]

    def list_all_stage_events(self, task_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM stage_events WHERE stream_id=? ORDER BY seq ASC", (f"task-{task_id}",),
        )
        return [_stage_event(r) for r in rows]

    def find_stage_events_by_kind(self, task_id: str, kinds: list[str] | tuple[str, ...]) -> list[dict[str, Any]]:
        if not kinds:
            return []
        marks = ",".join("?" for _ in kinds)
        rows = self.db.query(
            f"SELECT * FROM stage_events WHERE stream_id=? AND kind IN ({marks}) ORDER BY seq ASC",
            (f"task-{task_id}", *kinds),
        )
        return [_stage_event(r) for r in rows]

    def insert_stage_event(
        self,
        conn: sqlite3.Connection,
        *,
        stream_id: str,
        seq: int,
        event_id: str,
        kind: str,
        payload: dict[str, Any],
        actor_session_id: str | None = None,
        actor_source: str = "system",
        correlation_id: str | None = None,
        caused_by: str | None = None,
        revision: int | None = None,
        turn_id: str | None = None,
        assignment_id: str | None = None,
        attempt_id: str | None = None,
        policy_hash: str | None = None,
        created_at: str | None = None,
    ) -> dict[str, Any]:
        now = created_at or utc_now()
        row_id = new_id("sev")
        conn.execute(
            """
            INSERT INTO stage_events(
                id, event_id, stream_id, seq, kind, actor_session_id, actor_source,
                correlation_id, caused_by, revision, payload_json, created_at,
                turn_id, assignment_id, attempt_id, policy_hash
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                row_id, event_id, stream_id, int(seq), kind, actor_session_id, actor_source,
                correlation_id, caused_by, revision, _dumps(payload), now,
                turn_id, assignment_id, attempt_id, policy_hash,
            ),
        )
        return {
            "id": row_id, "event_id": event_id, "stream_id": stream_id, "seq": int(seq),
            "kind": kind, "actor_session_id": actor_session_id, "actor_source": actor_source,
            "correlation_id": correlation_id, "caused_by": caused_by, "revision": revision,
            "turn_id": turn_id, "assignment_id": assignment_id, "attempt_id": attempt_id,
            "policy_hash": policy_hash, "payload": payload, "created_at": now,
        }

    # -- projections -------------------------------------------------------
    def list_projections(self, task_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM stage_projection WHERE task_id=? ORDER BY seq ASC, stage_id ASC", (task_id,),
        )
        return [_projection(r) for r in rows]

    def get_projection(self, stage_id: str) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM stage_projection WHERE stage_id=?", (stage_id,))
        return _projection(row) if row is not None else None

    def get_projection_conn(self, conn: sqlite3.Connection, stage_id: str) -> dict[str, Any] | None:
        row = conn.execute("SELECT * FROM stage_projection WHERE stage_id=?", (stage_id,)).fetchone()
        return _projection(row) if row is not None else None

    def upsert_projection(self, conn: sqlite3.Connection, proj: dict[str, Any]) -> None:
        now = utc_now()
        conn.execute(
            """
            INSERT INTO stage_projection(
                stage_id, task_id, plan_item_id, seq, title, status, attempt, reject_count,
                max_rework, max_reject, current_revision, producer_session_id,
                reviewer_session_id, verifier_session_id, exit_criteria_json, depends_on_json,
                baseline_paths_json, baseline_commit,
                rollback_to_stage_id, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(stage_id) DO UPDATE SET
                task_id=excluded.task_id, plan_item_id=excluded.plan_item_id,
                seq=excluded.seq, title=excluded.title, status=excluded.status,
                attempt=excluded.attempt, reject_count=excluded.reject_count,
                max_rework=excluded.max_rework, max_reject=excluded.max_reject,
                current_revision=excluded.current_revision,
                producer_session_id=excluded.producer_session_id,
                reviewer_session_id=excluded.reviewer_session_id,
                verifier_session_id=excluded.verifier_session_id,
                exit_criteria_json=excluded.exit_criteria_json,
                depends_on_json=excluded.depends_on_json,
                baseline_paths_json=excluded.baseline_paths_json,
                baseline_commit=excluded.baseline_commit,
                rollback_to_stage_id=excluded.rollback_to_stage_id,
                updated_at=excluded.updated_at
            """,
            (
                proj["stage_id"], proj["task_id"], proj.get("plan_item_id"), int(proj.get("seq", 0)),
                proj.get("title", ""), proj.get("status", "pending"), int(proj.get("attempt", 0)),
                int(proj.get("reject_count", 0)), int(proj.get("max_rework", 2)),
                int(proj.get("max_reject", 1)), int(proj.get("current_revision", 0)),
                proj.get("producer_session_id"), proj.get("reviewer_session_id"),
                proj.get("verifier_session_id"),
                _dumps(proj.get("exit_criteria") or []), _dumps(proj.get("depends_on") or []),
                _dumps(proj.get("baseline_paths") or []), proj.get("baseline_commit"),
                proj.get("rollback_to_stage_id"), now,
            ),
        )

    def delete_projections_for_task(self, task_id: str) -> None:
        self.db.execute("DELETE FROM stage_projection WHERE task_id=?", (task_id,))

    def upsert_artifact(
        self,
        conn: sqlite3.Connection,
        *,
        stage_id: str,
        revision: int,
        ref: str,
        summary: str,
        actor_session_id: str | None,
        commit_sha: str | None = None,
    ) -> None:
        conn.execute(
            """
            INSERT INTO stage_artifacts(stage_id, revision, ref, summary, actor_session_id, commit_sha, created_at)
            VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(stage_id, revision) DO UPDATE SET
                ref=excluded.ref, summary=excluded.summary,
                actor_session_id=excluded.actor_session_id, commit_sha=excluded.commit_sha,
                created_at=excluded.created_at
            """,
            (stage_id, int(revision), ref or "", summary or "", actor_session_id, commit_sha, utc_now()),
        )

    def list_artifacts(self, stage_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM stage_artifacts WHERE stage_id=? ORDER BY revision ASC", (stage_id,),
        )
        return [dict(r) for r in rows]

    def insert_review(
        self,
        conn: sqlite3.Connection,
        *,
        stage_id: str,
        revision: int,
        decision: str,
        feedback: dict[str, Any],
        actor: str,
        event_id: str,
        gate_role: str = "verifier",
    ) -> None:
        clean_gate = "reviewer" if gate_role == "reviewer" else "verifier"
        conn.execute(
            """
            INSERT INTO stage_reviews(
                id, stage_id, revision, gate_role, decision, feedback_json, actor, event_id, created_at
            ) VALUES (?,?,?,?,?,?,?,?,?)
            ON CONFLICT(stage_id, revision, gate_role) DO UPDATE SET
                decision=excluded.decision, feedback_json=excluded.feedback_json,
                actor=excluded.actor, event_id=excluded.event_id, created_at=excluded.created_at
            """,
            (
                new_id("srev"), stage_id, int(revision), clean_gate, decision, _dumps(feedback),
                actor, event_id, utc_now(),
            ),
        )

    def list_reviews(self, stage_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM stage_reviews WHERE stage_id=? ORDER BY created_at ASC", (stage_id,),
        )
        out: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["feedback"] = _loads(item.pop("feedback_json", "{}"), {})
            out.append(item)
        return out

    def list_reviews_for_task(self, task_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            """
            SELECT r.* FROM stage_reviews r
            JOIN stage_projection p ON p.stage_id = r.stage_id
            WHERE p.task_id=? ORDER BY r.created_at ASC
            """,
            (task_id,),
        )
        out: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["feedback"] = _loads(item.pop("feedback_json", "{}"), {})
            out.append(item)
        return out

    # -- verifier baselines + reports (migration 32) ----------------------
    def get_stage_baseline(self, stage_id: str) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM stage_baselines WHERE stage_id=?", (stage_id,))
        if row is None:
            return None
        return {
            "stage_id": row["stage_id"],
            "task_id": row["task_id"],
            "paths": _loads(row["paths_json"], []),
            "hashes": _loads(row["hashes_json"], {}),
            "commit_sha": row["commit_sha"],
            "locked_by": row["locked_by"],
            "locked_at": row["locked_at"],
        }

    def lock_stage_baseline(
        self,
        *,
        stage_id: str,
        task_id: str,
        paths: list[str],
        hashes: dict[str, str],
        commit_sha: str | None = None,
        locked_by: str | None = None,
    ) -> dict[str, Any]:
        existing = self.get_stage_baseline(stage_id)
        if existing is not None:
            return existing
        record = {
            "stage_id": stage_id,
            "task_id": task_id,
            "paths": [str(p) for p in paths],
            "hashes": {str(k): str(v) for k, v in hashes.items()},
            "commit_sha": commit_sha,
            "locked_by": locked_by,
            "locked_at": utc_now(),
        }
        self.db.execute(
            """
            INSERT OR IGNORE INTO stage_baselines(
                stage_id, task_id, paths_json, hashes_json, commit_sha, locked_by, locked_at
            ) VALUES (?,?,?,?,?,?,?)
            """,
            (
                stage_id, task_id, _dumps(record["paths"]), _dumps(record["hashes"]),
                commit_sha, locked_by, record["locked_at"],
            ),
        )
        return self.get_stage_baseline(stage_id) or record

    def insert_verification_report(
        self, conn: sqlite3.Connection, report: dict[str, Any],
    ) -> dict[str, Any]:
        record = {
            "id": report.get("id") or new_id("vrep"),
            "task_id": report["task_id"],
            "stage_id": report["stage_id"],
            "revision": int(report["revision"]),
            "gate_role": "reviewer" if report.get("gate_role") == "reviewer" else "verifier",
            "decision": report["decision"],
            "requested_decision": str(report.get("requested_decision") or report["decision"]),
            "objective_passed": bool(report.get("objective_passed")),
            "summary": str(report.get("summary") or ""),
            "checks": list(report.get("checks") or []),
            "suggestions": list(report.get("suggestions") or []),
            "replay": dict(report.get("replay") or {}),
            "report": dict(report.get("report") or report),
            "actor_session_id": report.get("actor_session_id"),
            "created_at": report.get("created_at") or utc_now(),
        }
        conn.execute(
            """
            INSERT INTO verification_reports(
                id, task_id, stage_id, revision, gate_role, decision, requested_decision,
                objective_passed, summary, checks_json, suggestions_json,
                replay_json, report_json, actor_session_id, created_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(stage_id, revision, gate_role) DO UPDATE SET
                decision=excluded.decision, requested_decision=excluded.requested_decision,
                objective_passed=excluded.objective_passed, summary=excluded.summary,
                checks_json=excluded.checks_json, suggestions_json=excluded.suggestions_json,
                replay_json=excluded.replay_json, report_json=excluded.report_json,
                actor_session_id=excluded.actor_session_id, created_at=excluded.created_at
            """,
            (
                record["id"], record["task_id"], record["stage_id"], record["revision"],
                record["gate_role"], record["decision"], record["requested_decision"],
                1 if record["objective_passed"] else 0, record["summary"],
                _dumps(record["checks"]), _dumps(record["suggestions"]),
                _dumps(record["replay"]), _dumps(record["report"]),
                record["actor_session_id"], record["created_at"],
            ),
        )
        return record

    def list_verification_reports(self, stage_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM verification_reports WHERE stage_id=? ORDER BY revision ASC, created_at ASC",
            (stage_id,),
        )
        return [_verification_report(row) for row in rows]

    def list_verification_reports_for_task(self, task_id: str) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT * FROM verification_reports WHERE task_id=? ORDER BY created_at ASC",
            (task_id,),
        )
        return [_verification_report(row) for row in rows]

    def stage_metrics(self) -> dict[str, Any]:
        decisions = {
            row["decision"]: int(row["n"])
            for row in self.db.query("SELECT decision, COUNT(*) AS n FROM stage_reviews GROUP BY decision")
        }
        total = sum(decisions.values())
        awaiting = int(self.db.scalar(
            "SELECT COUNT(*) FROM stage_projection WHERE status='awaiting_review'",
        ) or 0)
        awaiting_verification = int(self.db.scalar(
            "SELECT COUNT(*) FROM stage_projection WHERE status='awaiting_verification'",
        ) or 0)
        events = int(self.db.scalar("SELECT COUNT(*) FROM stage_events") or 0)
        artifacts = int(self.db.scalar("SELECT COUNT(*) FROM stage_artifacts") or 0)
        escalations = int(self.db.scalar(
            "SELECT COUNT(*) FROM stage_events WHERE kind='stage.escalated'",
        ) or 0)
        return {
            "events_total": events,
            "awaiting_review": awaiting,
            "awaiting_verification": awaiting_verification,
            "artifacts_total": artifacts,
            "reviews_total": total,
            "pass_total": decisions.get("pass", 0),
            "rework_total": decisions.get("rework", 0),
            "reject_total": decisions.get("reject", 0),
            "rework_rate": round(decisions.get("rework", 0) / total, 4) if total else 0.0,
            "reject_rate": round(decisions.get("reject", 0) / total, 4) if total else 0.0,
            "escalations_total": escalations,
        }

    def list_plan_item_rows_conn(self, conn: sqlite3.Connection, task_id: str) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT * FROM plan_items WHERE task_id=? ORDER BY seq ASC, created_at ASC", (task_id,),
        ).fetchall()
        return [_plan_item(row) for row in rows]

    def current_baseline_conn(self, conn: sqlite3.Connection, task_id: str) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT * FROM plan_baselines WHERE task_id=? AND is_current=1 ORDER BY version DESC LIMIT 1",
            (task_id,),
        ).fetchone()
        return _baseline(row) if row is not None else None

    def pending_baseline_conn(self, conn: sqlite3.Connection, task_id: str) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT * FROM plan_baselines WHERE task_id=? AND is_current=1 AND approval_status='pending_approval' LIMIT 1",
            (task_id,),
        ).fetchone()
        return _baseline(row) if row is not None else None

    def baseline_locked_conn(self, conn: sqlite3.Connection, task_id: str) -> bool | None:
        row = conn.execute(
            "SELECT locked FROM plan_baselines WHERE task_id=? AND is_current=1", (task_id,),
        ).fetchone()
        return bool(row["locked"]) if row is not None else None

    def task_id_for_plan_item_conn(self, conn: sqlite3.Connection, item_id: str) -> str | None:
        row = conn.execute("SELECT task_id FROM plan_items WHERE id=?", (item_id,)).fetchone()
        return str(row["task_id"]) if row is not None else None

    def latest_correlation_conn(self, conn: sqlite3.Connection, stream_id: str) -> str | None:
        row = conn.execute(
            "SELECT correlation_id FROM stage_events WHERE stream_id=? AND correlation_id IS NOT NULL ORDER BY seq DESC LIMIT 1",
            (stream_id,),
        ).fetchone()
        return str(row["correlation_id"]) if row is not None else None

    def list_reviews_conn(self, conn: sqlite3.Connection, stage_id: str) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT * FROM stage_reviews WHERE stage_id=? ORDER BY created_at ASC", (stage_id,),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["feedback"] = _loads(item.pop("feedback_json", "{}"), {})
            out.append(item)
        return out

    def get_stream_version(self, stream_id: str) -> int:
        return int(self.db.scalar("SELECT version FROM stream_versions WHERE stream_id=?", (stream_id,)) or 0)

    def list_projections_conn(self, conn: sqlite3.Connection, task_id: str) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT stage_id FROM stage_projection WHERE task_id=? ORDER BY seq ASC, stage_id ASC", (task_id,),
        ).fetchall()
        out = []
        for row in rows:
            proj = self.get_projection_conn(conn, str(row["stage_id"]))
            if proj is not None:
                out.append(proj)
        return out

    def clear_task_projection(self, conn: sqlite3.Connection, task_id: str) -> None:
        old_ids = [str(r["stage_id"]) for r in conn.execute(
            "SELECT stage_id FROM stage_projection WHERE task_id=?", (task_id,),
        ).fetchall()]
        conn.execute("DELETE FROM stage_projection WHERE task_id=?", (task_id,))
        for sid in old_ids:
            conn.execute("DELETE FROM stage_artifacts WHERE stage_id=?", (sid,))
            conn.execute("DELETE FROM stage_reviews WHERE stage_id=?", (sid,))
            conn.execute("DELETE FROM verification_reports WHERE stage_id=?", (sid,))

    def stale_review_candidates(self) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT p.stage_id, p.task_id, p.current_revision, p.updated_at, t.constraints_json "
            "FROM stage_projection p JOIN tasks t ON t.id=p.task_id "
            "WHERE p.status IN ('awaiting_review','awaiting_verification')",
        )
        return [dict(r) for r in rows]

    def task_id_for_group(self, group_id: str) -> str | None:
        row = self.db.query_one("SELECT task_id FROM agent_groups WHERE id=?", (group_id,))
        return str(row["task_id"]) if row is not None and row["task_id"] else None

    def group_id_for_task(self, task_id: str) -> str | None:
        row = self.db.query_one(
            "SELECT id FROM agent_groups WHERE task_id=? AND status != 'archived' ORDER BY created_at LIMIT 1",
            (task_id,),
        )
        return str(row["id"]) if row is not None else None

    def has_stage_plan(self, task_id: str) -> bool:
        row = self.db.query_one("SELECT 1 AS x FROM stage_projection WHERE task_id=? LIMIT 1", (task_id,))
        return row is not None

    def add_task_intent_signal(
        self,
        *,
        task_id: str,
        group_id: str | None,
        session_id: str,
        turn_id: str | None,
        kind: str,
        reason: str,
        details: dict[str, Any],
    ) -> str:
        signal_id = new_id("gis")
        self.db.run_transaction(
            lambda conn: conn.execute(
                """
                INSERT INTO group_intent_signals(
                    id, group_id, session_id, turn_id, kind, reason,
                    details_json, status, created_at, scope
                ) VALUES (?,?,?,?,?,?,?,'open',?,?)
                """,
                (
                    signal_id, group_id or task_id, session_id, turn_id, kind, reason or "",
                    _dumps(details or {}), utc_now(), "task" if not group_id else "group",
                ),
            )
        )
        return signal_id