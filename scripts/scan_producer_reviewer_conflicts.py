"""扫描 stage 身份冲突：producer = reviewer/verifier 及历史自审/自验记录。

模型口径（当前实现）：verifier 不是独立 session 字段，而是 reviewer 的专门化
mode；运行时权威绑定是 ``stage_projection.producer_session_id`` /
``reviewer_session_id``。``group_member_policy.stage_roles`` 只是只读隔离等
角色元数据，不决定 stage 归属。

扫描项：
1. stage_projection: producer_session_id = reviewer_session_id（同时覆盖
   producer = reviewer 与 producer = verifier；reviewer = verifier 天然同体，
   属合法审阅模式，不列为冲突）；
2. verification_reports.actor_session_id = producer_session_id
   （producer = verifier 历史自验，passed 阶段最危险）；
3. stage_reviews.actor = producer_session_id（producer = reviewer 历史自审）；
4. verification_reports.actor_session_id 为空（历史缺 actor，gate 会以
   verifier_actor_missing 拒绝；passed 报告最危险）；
4. group_member_policy.stage_roles_json 同一成员同时声明 producer 与
   reviewer/verifier/auditor。

用法::

    python scripts/scan_producer_reviewer_conflicts.py --db <workbench.db>
    python scripts/scan_producer_reviewer_conflicts.py --data-dir <data_dir> --json

退出码：0=扫描完成；1=带 ``--fail-on-conflicts`` 且发现冲突；2=数据库不可读。
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path


def _default_db() -> Path | None:
    data_dir = os.environ.get("AGENT_WORKBENCH_DATA_DIR")
    if data_dir:
        candidate = Path(data_dir) / "workbench.db"
        if candidate.exists():
            return candidate
    local = os.environ.get("LOCALAPPDATA")
    if local:
        for suffix in ("data/workbench.db", "data/data/workbench.db"):
            candidate = Path(local) / "AgentWorkbench" / suffix
            if candidate.exists():
                return candidate
    return None


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def _declared_roles(raw: str | None) -> set[str]:
    try:
        data = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return set()
    if not isinstance(data, dict):
        return set()
    declared: set[str] = set()
    for key in ("role", "default"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            declared.add(value.strip().lower())
    values = data.get("roles")
    if isinstance(values, list):
        declared.update(str(v).strip().lower() for v in values if str(v).strip())
    return declared


def scan(db_path: Path) -> dict:
    if not db_path.exists():
        raise FileNotFoundError(str(db_path))
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        conflicts: list[dict] = []

        proj_cols = _table_columns(conn, "stage_projection")
        projections: dict[str, dict] = {}
        if {"stage_id", "task_id", "producer_session_id", "reviewer_session_id"} <= proj_cols:
            rows = conn.execute(
                "SELECT stage_id, task_id, producer_session_id, reviewer_session_id, status "
                "FROM stage_projection ORDER BY task_id, stage_id"
            ).fetchall()
            for stage_id, task_id, producer, reviewer, status in rows:
                projections[str(stage_id)] = {
                    "task_id": task_id,
                    "producer_session_id": producer,
                    "reviewer_session_id": reviewer,
                    "status": status,
                }
                if producer and reviewer and str(producer) == str(reviewer):
                    conflicts.append({
                        "kind": "producer=reviewer/verifier_config",
                        "task_id": task_id,
                        "stage_id": stage_id,
                        "stage_status": status,
                        "producer_session_id": producer,
                        "reviewer_session_id": reviewer,
                        "legacy_passed": status == "passed",
                        "gate_reason_code": "producer_equals_reviewer_or_verifier_config",
                    })

        report_cols = _table_columns(conn, "verification_reports")
        if {"stage_id", "revision", "decision", "actor_session_id"} <= report_cols:
            for stage_id, revision, decision, actor in conn.execute(
                "SELECT stage_id, revision, decision, actor_session_id "
                "FROM verification_reports ORDER BY stage_id, revision"
            ).fetchall():
                proj = projections.get(str(stage_id))
                producer = (proj or {}).get("producer_session_id")
                actor_text = str(actor or "").strip()
                if not actor_text:
                    status = (proj or {}).get("status")
                    conflicts.append({
                        "kind": "verifier_actor_missing",
                        "task_id": (proj or {}).get("task_id"),
                        "stage_id": stage_id,
                        "stage_status": status,
                        "revision": revision,
                        "decision": decision,
                        "producer_session_id": producer,
                        "verifier_actor_session_id": None,
                        "legacy_passed": status == "passed" and decision == "pass",
                        "gate_reason_code": "verifier_actor_missing",
                    })
                elif producer and str(actor) == str(producer):
                    status = (proj or {}).get("status")
                    conflicts.append({
                        "kind": "producer=verifier_report_actor",
                        "task_id": (proj or {}).get("task_id"),
                        "stage_id": stage_id,
                        "stage_status": status,
                        "revision": revision,
                        "decision": decision,
                        "producer_session_id": producer,
                        "verifier_actor_session_id": actor,
                        "legacy_passed": status == "passed" and decision == "pass",
                        "gate_reason_code": "producer_equals_verifier_legacy",
                    })

        review_cols = _table_columns(conn, "stage_reviews")
        if {"stage_id", "revision", "decision", "actor"} <= review_cols:
            for stage_id, revision, decision, actor in conn.execute(
                "SELECT stage_id, revision, decision, actor "
                "FROM stage_reviews ORDER BY stage_id, revision"
            ).fetchall():
                proj = projections.get(str(stage_id))
                producer = (proj or {}).get("producer_session_id")
                if producer and actor and str(actor) == str(producer):
                    status = (proj or {}).get("status")
                    conflicts.append({
                        "kind": "producer=reviewer_decision_actor",
                        "task_id": (proj or {}).get("task_id"),
                        "stage_id": stage_id,
                        "stage_status": status,
                        "revision": revision,
                        "decision": decision,
                        "producer_session_id": producer,
                        "reviewer_actor_session_id": actor,
                        "legacy_passed": status == "passed" and decision == "pass",
                        "gate_reason_code": "producer_equals_reviewer_legacy",
                    })

        policy_cols = _table_columns(conn, "group_member_policy")
        if {"group_id", "session_id", "stage_roles_json"} <= policy_cols:
            for group_id, session_id, raw in conn.execute(
                "SELECT group_id, session_id, stage_roles_json "
                "FROM group_member_policy ORDER BY group_id, session_id"
            ).fetchall():
                declared = _declared_roles(raw)
                audit_roles = declared & {"reviewer", "verifier", "auditor"}
                if "producer" in declared and audit_roles:
                    conflicts.append({
                        "kind": "stage_roles_policy_conflict",
                        "group_id": group_id,
                        "session_id": session_id,
                        "declared_roles": sorted(declared),
                    })

        by_kind: dict[str, int] = {}
        for item in conflicts:
            by_kind[item["kind"]] = by_kind.get(item["kind"], 0) + 1
        return {
            "db": str(db_path),
            "conflicts": len(conflicts),
            "by_kind": by_kind,
            "legacy_passed_conflicts": sum(1 for c in conflicts if c.get("legacy_passed")),
            "items": conflicts,
            "note": (
                "verifier 是 reviewer 的专门化 mode（同一 reviewer_session_id），"
                "因此 producer=verifier 等价于 producer=reviewer；"
                "reviewer=verifier 是合法审阅模式，不列为冲突。"
            ),
        }
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=None)
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--fail-on-conflicts", action="store_true")
    args = parser.parse_args(argv)
    db_path = args.db
    if db_path is None and args.data_dir is not None:
        db_path = args.data_dir / "workbench.db"
    if db_path is None:
        db_path = _default_db()
    if db_path is None or not db_path.exists():
        print("数据库不存在或不可读", file=sys.stderr)
        return 2
    try:
        result = scan(db_path)
    except (OSError, sqlite3.Error) as exc:
        print(f"扫描失败：{exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(
            f"conflicts={result['conflicts']} legacy_passed={result['legacy_passed_conflicts']} "
            f"by_kind={result['by_kind']}"
        )
        for item in result["items"]:
            print(json.dumps(item, ensure_ascii=False))
        print(result["note"])
    if args.fail_on_conflicts and result["conflicts"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())