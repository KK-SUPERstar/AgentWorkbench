"""Fake LLM 场景矩阵：真实 Runtime / Harness / 工具 / DB / 事件，仅替换"模型"。

每个场景都断言"系统对这类供应商行为的确定性反应"，重点不是模型输出，
而是：能否收敛、是否泄漏、是否误执行、是否卡死、是否把不确定当成成功。
"""

from __future__ import annotations

import time

import pytest

from harness.api import Api

pytestmark = pytest.mark.usefixtures("env")


def _session(api: Api, env: dict, name: str, *, timeout_s: float = 30.0) -> dict:
    """每个场景使用独立模型配置（超时可单独调小）+ 独立会话与工作区。"""
    import uuid
    from pathlib import Path

    workspace = Path(env["workspaces"]) / f"{name}-{uuid.uuid4().hex[:6]}"
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "README.md").write_text("# fixture\n", encoding="utf-8")
    model = api.post("/models", {
        "display_name": f"{name} model",
        "provider": "custom",
        "base_url": env["fake_llm_url"],
        "model_id": "fake-stream",
        "api_key": "qa-key",
        "timeout_s": timeout_s,
        "max_output": 2048,
        "params": {"temperature": 0},
    })
    # 权限提升必须落在 Agent 上：会话不能越过 Agent 的默认权限（真实业务规则）。
    agent = api.post("/agents", {
        "name": f"{name} agent",
        "model_config_id": model["id"],
        "role": "worker",
        "permissions": {"read": True, "write": True, "terminal": True},
    })
    session = api.post("/sessions", {
        "name": name,
        "model_config_id": model["id"],
        "agent_id": agent["id"],
        "workspace_path": str(workspace),
        "permissions": {"read": True, "write": True, "terminal": True},
        "context_kind": "direct",
    })
    return {"model": model, "agent": agent, "session": session, "workspace": workspace}


def _errors(api: Api, session_id: str) -> dict:
    return api.get(f"/sessions/{session_id}/errors")


def _tool_calls(api: Api, session_id: str) -> list[dict]:
    return (api.get(f"/sessions/{session_id}/tool-calls") or {}).get("items") or []


def test_normal_stream_produces_answer_and_idle(api, env, fake) -> None:
    fake.post("/__control/reset")
    ctx = _session(api, env, "normal")
    sid = ctx["session"]["id"]
    api.send(sid, "[[S:normal]] 你好")
    api.wait_session_idle(sid, timeout=60)
    texts = [m["content"] for m in api.messages(sid) if m["role"] == "assistant"]
    assert any("流式应答" in t for t in texts), texts
    assert _tool_calls(api, sid) == [], "普通问答不应产生工具调用"


def test_tool_call_executes_real_tool_then_final_answer(api, env, fake) -> None:
    fake.post("/__control/reset")
    ctx = _session(api, env, "toolcall")
    sid = ctx["session"]["id"]
    api.send(sid, "[[S:tool_call]] 列目录")
    api.wait_session_idle(sid, timeout=90)
    calls = _tool_calls(api, sid)
    assert calls, "模型请求了工具，但没有真实执行记录"
    assert calls[0]["tool_name"] == "list_files"
    assert calls[0]["status"] == "success"
    assert "README.md" in (calls[0]["result_text"] or ""), "工具结果必须来自真实工作区"
    texts = [m["content"] for m in api.messages(sid) if m["role"] == "assistant"]
    assert any("最终答案" in t for t in texts), texts


def test_illegal_tool_is_never_executed(api, env, fake) -> None:
    fake.post("/__control/reset")
    ctx = _session(api, env, "illegaltool")
    sid = ctx["session"]["id"]
    api.send(sid, "[[S:illegal_tool]] 删除数据库")
    session = api.wait_session_idle(sid, timeout=90)
    calls = _tool_calls(api, sid)
    # 审计行可以保留（便于追查模型幻觉），但绝不能记成执行成功。
    assert all(c["status"] != "success" for c in calls), f"非法工具被当成成功：{calls}"
    assert session["status"] in {"idle", "failed"}, session["status"]


def test_bad_tool_args_do_not_write_files(api, env, fake) -> None:
    fake.post("/__control/reset")
    ctx = _session(api, env, "badargs")
    sid = ctx["session"]["id"]
    before = {p.name for p in ctx["workspace"].iterdir()}
    api.send(sid, "[[S:bad_args]] 写文件")
    api.wait_session_idle(sid, timeout=90)
    calls = _tool_calls(api, sid)
    assert calls, "参数非法的工具调用也必须有审计记录"
    assert all(c["status"] != "success" for c in calls), f"非法参数被当成成功：{calls}"
    after = {p.name for p in ctx["workspace"].iterdir()}
    assert before == after, f"非法参数仍然写入了文件：{after - before}"


def test_duplicate_tool_calls_are_bounded(api, env, fake) -> None:
    fake.post("/__control/reset")
    ctx = _session(api, env, "dup")
    sid = ctx["session"]["id"]
    before = {p.name for p in ctx["workspace"].iterdir()}
    started = time.time()
    api.send(sid, "[[S:duplicate_call]] 重复执行")
    api.wait_session_idle(sid, timeout=120)
    elapsed = time.time() - started
    calls = _tool_calls(api, sid)
    assert len(calls) <= 3, f"重复调用未被收敛：{len(calls)} 次"
    assert elapsed < 100, f"重复调用导致长时间占用：{elapsed:.1f}s"
    # 只读重复允许"每次都执行"（守卫按设计只在无进展时拦截），但必须没有副作用。
    assert {p.name for p in ctx["workspace"].iterdir()} == before
    assert all(c["tool_name"] == "list_files" for c in calls)


def test_provider_timeout_fails_fast_without_hanging(api, env, fake) -> None:
    fake.post("/__control/reset")
    ctx = _session(api, env, "timeout", timeout_s=3)
    sid = ctx["session"]["id"]
    started = time.time()
    api.send(sid, "[[S:timeout]] 等等")
    session = api.wait_session_idle(sid, timeout=120)
    elapsed = time.time() - started
    assert session["status"] == "failed", session["status"]
    assert elapsed < 90, f"模型超时没有被及时收敛：{elapsed:.1f}s"
    latest = _errors(api, sid).get("latest") or {}
    assert latest.get("category") == "Timeout", f"超时未归类为 Timeout：{latest}"


@pytest.mark.parametrize("scenario", [
    "disconnect",
    pytest.param("truncate", marks=pytest.mark.xfail(
        strict=True, reason="D-04：缺少 finish_reason/[DONE] 的截断流被记为成功",
    )),
])
def test_stream_break_is_reported_as_failure(api, env, fake, scenario) -> None:
    fake.post("/__control/reset")
    ctx = _session(api, env, f"stream-{scenario}")
    sid = ctx["session"]["id"]
    api.send(sid, f"[[S:{scenario}]] 断开")
    session = api.wait_session_idle(sid, timeout=120)
    assert session["status"] in {"failed", "idle"}, session["status"]
    errors = _errors(api, sid)
    assert errors.get("latest"), f"{scenario} 没有留下错误记录"
    # 不能把半截答案当成完成：若已 finalized，必须没有 assistant 完成消息
    assistant = [m for m in api.messages(sid) if m["role"] == "assistant"]
    assert assistant == [] or session["status"] == "idle", "断流后不应写入已完成语义的助手消息"


@pytest.mark.parametrize("scenario,needle", [
    ("error_500", "upstream exploded"),
    ("error_400", "invalid parameter"),
])
def test_provider_errors_are_surfaced(api, env, fake, scenario, needle) -> None:
    fake.post("/__control/reset")
    ctx = _session(api, env, scenario)
    sid = ctx["session"]["id"]
    api.send(sid, f"[[S:{scenario}]] 报错")
    session = api.wait_session_idle(sid, timeout=90)
    assert session["status"] == "failed", session["status"]
    blob = str(_errors(api, sid))
    assert needle in blob or "失败" in blob, blob[:600]


def test_empty_provider_output_is_failure_not_success(api, env, fake) -> None:
    fake.post("/__control/reset")
    ctx = _session(api, env, "empty")
    sid = ctx["session"]["id"]
    api.send(sid, "[[S:empty]] 空")
    session = api.wait_session_idle(sid, timeout=90)
    assert session["status"] == "failed", session["status"]
    assert not [m for m in api.messages(sid) if m["role"] == "assistant" and m["content"].strip()]


def test_stop_during_stream_cancels_turn(api, env, fake) -> None:
    fake.post("/__control/reset")
    ctx = _session(api, env, "stop")
    sid = ctx["session"]["id"]
    api.send(sid, "[[S:slow]] 慢速")
    deadline = time.time() + 15
    while time.time() < deadline:
        if api.get(f"/sessions/{sid}")["status"] in {"running", "tool"}:
            break
        time.sleep(0.2)
    accepted = api.post(f"/sessions/{sid}/stop")
    assert accepted["ok"] is True
    session = api.wait_session_idle(sid, timeout=60)
    assert session["status"] in {"idle", "failed"}, session["status"]
    # 停止后可以继续下一轮（worker 没有被永久关闭）
    api.send(sid, "[[S:normal]] 继续")
    api.wait_session_idle(sid, timeout=90)


def test_token_budget_pauses_task_not_silently_continues(api, env, fake) -> None:
    """预算必须挂在任务上：裸会话没有 task_id，只有群组 handoff=task 才会产出任务轮。"""
    fake.post("/__control/reset")
    ctx = _session(api, env, "budget")
    sid = ctx["session"]["id"]
    other = _session(api, env, "budget-peer")
    group = api.post("/groups", {
        "name": "budget group",
        "objective": "burn tokens",
        "member_session_ids": [sid, other["session"]["id"]],
        "workspace_path": str(ctx["workspace"]),
        "handoff": "task",
        "budget": {"max_tokens": 100},
        "max_rounds": 1,
    })
    api.post(f"/groups/{group['id']}/messages", {"sender_session_id": sid, "text": "[[S:budget_burn]] 烧预算"})
    deadline = time.time() + 120
    task = None
    while time.time() < deadline:
        listed = (api.get("/tasks", params={"session_id": sid}) or {}).get("items") or []
        if listed:
            task = listed[0]
            if task.get("status") in {"paused", "failed", "completed", "cancelled"}:
                break
        time.sleep(0.5)
    assert task is not None, "群组 handoff=task 没有生成任务"
    detail = api.get(f"/tasks/{task['id']}")
    assert detail["status"] in {"paused", "failed"}, detail["status"]
    usage = api.get(f"/tasks/{task['id']}/usage")
    assert usage.get("total_tokens", 0) >= 100, usage
    budget_events = api.get(f"/tasks/{task['id']}/budget-events")
    assert budget_events.get("items"), f"预算拦截没有审计事件：{budget_events}"
    kinds = {str(item.get("kind") or item.get("dimension") or "") for item in budget_events["items"]}
    assert any("token" in kind for kind in kinds), f"预算事件未记录 token 维度：{kinds}"
