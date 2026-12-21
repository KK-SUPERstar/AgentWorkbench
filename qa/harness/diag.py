"""一次性诊断脚本：复现"流被截断/非法工具"后的真实落库状态，供缺陷报告取证。

用法: python -m harness.diag <scenario>
"""

from __future__ import annotations

import json
import sys
import time
import uuid
from pathlib import Path

from harness.env import load_env


def main() -> int:
    scenario = sys.argv[1] if len(sys.argv) > 1 else "truncate"
    env = load_env("dev")
    from harness.api import Api

    api = Api(env["base_url"], env["token"])
    workspace = Path(env["workspaces"]) / f"diag-{scenario}-{uuid.uuid4().hex[:6]}"
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "README.md").write_text("# d\n", encoding="utf-8")
    model = api.post("/models", {
        "display_name": f"diag {scenario}", "provider": "custom",
        "base_url": env["fake_llm_url"], "model_id": "fake-stream",
        "api_key": "qa-key", "timeout_s": 20, "params": {"temperature": 0},
    })
    agent = api.post("/agents", {"name": f"diag {scenario}", "model_config_id": model["id"],
                                 "permissions": {"read": True, "write": True, "terminal": True}})
    session = api.post("/sessions", {"name": f"diag {scenario}", "model_config_id": model["id"],
                                     "agent_id": agent["id"], "workspace_path": str(workspace),
                                     "permissions": {"read": True, "write": True, "terminal": True},
                                     "context_kind": "direct"})
    sid = session["id"]
    api.send(sid, f"[[S:{scenario}]] probe")
    deadline = time.time() + 90
    while time.time() < deadline:
        snapshot = api.get(f"/sessions/{sid}")
        if snapshot["status"] not in {"running", "queued", "tool", "connecting"}:
            break
        time.sleep(0.5)
    report = {
        "scenario": scenario,
        "session": snapshot,
        "messages": api.messages(sid),
        "tool_calls": (api.get(f"/sessions/{sid}/tool-calls") or {}).get("items"),
        "errors": api.get(f"/sessions/{sid}/errors"),
        "events": api.get(f"/sessions/{sid}/events", params={"limit": 100}),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
