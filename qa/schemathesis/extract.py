"""从 Schemathesis JSON 报告里抽取失败项 + 复现所需的请求样例。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

for name in ("read", "write"):
    path = Path(r"G:\aw-merge\qa\reports\schemathesis") / name / "report.json"
    if not path.exists():
        print(f"[missing] {path}")
        continue
    data = json.loads(path.read_text(encoding="utf-8"))
    print(f"=== {name}: exit={data.get('exit_code')} complete={data.get('complete')} "
          f"failures={len(data.get('failures') or [])} errors={len(data.get('errors') or [])}")
    for failure in data.get("failures") or []:
        print(f"  [{failure.get('severity')}] {failure.get('code')} {failure.get('title')} "
              f"x{failure.get('count')}")
        for operation in failure.get("operations") or []:
            print(f"     - {operation}")
        detail = failure.get("failure_info") or failure.get("message")
        if detail:
            print(f"     ! {str(detail)[:300]}")
    for error in data.get("errors") or []:
        print(f"  [error] {error}")
    print()
