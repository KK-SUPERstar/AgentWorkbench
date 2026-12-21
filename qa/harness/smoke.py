"""环境冒烟：一次真实的 模型→Runtime→工具→SQLite→事件 闭环。

用途：在跑四套工具前，证明隔离环境本身可用（失败即环境问题，不是产品缺陷）。
"""

from __future__ import annotations

import json
import sys

from harness.env import QaEnv, load_env


def main() -> int:
    env = load_env(sys.argv[1] if len(sys.argv) > 1 else "dev")
    qa = QaEnv(label=env["label"])
    qa.backend_port = int(env["base_url"].rsplit(":", 1)[1])
    qa.fake_port = int(env["fake_llm_control"].rsplit(":", 1)[1])
    qa.token = env["token"]
    qa.data_root = __import__("pathlib").Path(env["data_root"])
    qa.workspaces = __import__("pathlib").Path(env["workspaces"])
    qa.logs = qa.data_root.parent / "logs"
    qa.evidence = qa.data_root.parent / "evidence"
    qa.run_dir = qa.data_root.parent

    seeded = qa.seed_core(name="Smoke")
    api = qa.client()
    session_id = seeded["session"]["id"]
    api.send(session_id, "[[S:tool_call]] 请列出当前目录")
    session = api.wait_session_idle(session_id, timeout=120)
    messages = api.messages(session_id)
    tool_calls = api.get(f"/sessions/{session_id}/tool-calls")
    print(json.dumps({
        "session_status": session.get("status"),
        "message_roles": [m.get("role") for m in messages],
        "assistant_text": [m.get("content") for m in messages if m.get("role") == "assistant"],
        "tool_calls": tool_calls,
    }, ensure_ascii=False, indent=2))
    ok = any(m.get("role") == "assistant" and m.get("content") for m in messages)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
