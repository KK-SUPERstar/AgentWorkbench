"""复现/验证：5xx 与边界参数（修复前后对比用）。"""

from __future__ import annotations

import json
from pathlib import Path

import httpx

ENV = json.loads(Path(r"G:\aw-merge\qa\.run\dev\env.json").read_text(encoding="utf-8"))

CASES = [
    ("GET", "/memory/entries/mem_nope", None),
    ("GET", "/tasks/task_nope/budget", None),
    ("GET", "/harness/guard/events?limit=99999999999999999999", None),
    ("GET", "/memory/audit?offset=99999999999999999999", None),
    ("GET", "/memory/audit?limit=99999999999999999999", None),
    ("POST", "/contexts/ctx_nope/cancel", {}),
    ("POST", "/supervisors", {}),
    ("POST", "/system/heartbeat", {}),
    ("POST", "/tasks", {"title": "t", "owner_session_id": "sess_nope"}),
    ("POST", "/models", {"display_name": "qa-junk"}),
]

with httpx.Client(
    base_url=ENV["base_url"],
    headers={"Authorization": f"Bearer {ENV['token']}"},
    timeout=60,
) as client:
    for method, path, payload in CASES:
        response = client.request(method, path, json=payload)
        body = response.text[:220].replace("\n", " ")
        print(f"{method} {path} -> {response.status_code} {body}")
        if path == "/models" and response.status_code == 200:
            client.delete(f"/models/{response.json()['id']}")
