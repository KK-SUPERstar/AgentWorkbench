"""扫描群组 ``member_intents_json`` 中残留的 legacy 纯字符串意图。

用于评估能否把 ``AGENT_WORKBENCH_INTENT_REQUIRE_STRUCTURED`` 从默认关闭
切到默认开启：只要还有非空 legacy 字符串，就不应开启严格模式，否则前端
旧格式编辑会被 400 拒绝。

用法::

    python scripts/scan_legacy_intents.py --db <workbench.db>
    python scripts/scan_legacy_intents.py --data-dir <data_dir> --fail-on-legacy

退出码：0=扫描完成（未带 --fail-on-legacy 或没有 legacy）；1=带
``--fail-on-legacy`` 且发现 legacy；2=数据库不可读。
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
        candidate = Path(local) / "AgentWorkbench" / "data" / "data" / "workbench.db"
        if candidate.exists():
            return candidate
    return None


def scan(db_path: Path) -> dict:
    if not db_path.exists():
        raise FileNotFoundError(str(db_path))
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_groups'"
        ).fetchone()
        if not has_table:
            return {"db": str(db_path), "groups": 0, "legacy_members": 0, "items": []}
        columns = {row[1] for row in conn.execute("PRAGMA table_info(agent_groups)")}
        if "member_intents_json" not in columns:
            return {"db": str(db_path), "groups": 0, "legacy_members": 0, "items": []}
        rows = conn.execute(
            "SELECT id, name, member_intents_json FROM agent_groups ORDER BY id"
        ).fetchall()
        items = []
        for group_id, name, raw in rows:
            try:
                data = json.loads(raw or "{}")
            except (TypeError, ValueError):
                data = {}
            if not isinstance(data, dict):
                continue
            for session_id, value in sorted(data.items()):
                if isinstance(value, str) and value.strip():
                    items.append(
                        {
                            "group_id": group_id,
                            "group_name": name,
                            "session_id": session_id,
                            "preview": value.strip()[:60],
                        }
                    )
        return {
            "db": str(db_path),
            "groups": len(rows),
            "legacy_members": len(items),
            "items": items,
        }
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, help="workbench.db 路径")
    parser.add_argument("--data-dir", type=Path, help="数据目录（其下 workbench.db）")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--fail-on-legacy", action="store_true", help="发现 legacy 时返回 1")
    args = parser.parse_args(argv)

    if args.db:
        db_path = args.db
    elif args.data_dir:
        db_path = args.data_dir / "workbench.db"
    else:
        db_path = _default_db() or (Path("workbench.db"))
    try:
        result = scan(db_path)
    except Exception as exc:  # noqa: BLE001 - 运维脚本需要稳定退出码
        print(f"scan failed: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(
            f"db={result['db']} groups={result['groups']} "
            f"legacy_members={result['legacy_members']}"
        )
        for item in result["items"]:
            print(
                f"  group={item['group_id']}({item['group_name']}) "
                f"session={item['session_id']} preview={item['preview']!r}"
            )
    if args.fail_on_legacy and result["legacy_members"] > 0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())