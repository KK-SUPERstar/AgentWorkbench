"""Fake LLM Server：只模拟模型响应，其余全部真实。

用途
----
AgentWorkbench 的 Runtime、Harness（预算/守卫/权限）、工具执行、SQLite 持久化
与 WebSocket 事件系统都必须使用真实实现；唯一被替换的是"模型供应商"这一层。
本服务实现 OpenAI 兼容的 ``/v1/chat/completions``（含 SSE 流式与工具调用），
用于确定性复现下列供应商行为：

    normal          正常文本流
    tool_call       流式工具调用（真实执行本地工具）后给出终答
    tool_chain      连续两次不同工具调用
    illegal_tool    请求不存在的工具（越权/幻觉工具）
    bad_args        工具参数非法（缺必填字段/类型错误）
    duplicate_call  同一工具同一参数连续 3 次（重复执行）
    timeout         TTFT 前长时间挂起（触发模型超时）
    disconnect      流中断开连接（截断）
    truncate        无 [DONE] 直接结束（不完整流）
    error_500       供应商 5xx
    error_400       供应商 400（非法参数）
    budget_burn     返回超大 usage（快速耗尽 Token 预算）
    slow            慢速流（供暂停/打断/并发观察）
    empty           返回空内容（Runtime 必须报"没有返回最终结果"）

控制面
------
    GET  /__control/health
    POST /__control/scenario   {"name": "...", "times": 1}   一次性/常驻场景
    GET  /__control/log        请求台账（用于断言"模型被真实调用了 N 次"）
    POST /__control/reset      清空台账与场景

也支持在用户消息里内联 ``[[S:scenario]]`` 直接指定场景，便于 Playwright 在
浏览器里输入一句话就切换供应商行为。
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI(title="AgentWorkbench Fake LLM", version="1.0")

STARTED = time.time()
_LOCK = threading.Lock()
_LOG: list[dict[str, Any]] = []
_SCENARIO: dict[str, Any] = {"name": "normal", "times": 0}

SCENARIOS = {
    "normal", "tool_call", "tool_chain", "illegal_tool", "bad_args",
    "duplicate_call", "timeout", "disconnect", "truncate", "error_500",
    "error_400", "budget_burn", "slow", "empty",
}

_MARKER = re.compile(r"\[\[S:([a-z0-9_]+)\]\]")


def _chunk(model: str, delta: dict[str, Any], finish: str | None = None) -> str:
    payload = {
        "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
        "object": "chat.completion.chunk",
        "created": int(STARTED),
        "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _tool_delta(index: int, call_id: str, name: str, args: dict[str, Any]) -> str:
    return json.dumps({"index": index, "id": call_id, "type": "function",
                       "function": {"name": name,
                                    "arguments": json.dumps(args, ensure_ascii=False)}},
                      ensure_ascii=False)


def _pick_scenario(text: str) -> str:
    inline = _MARKER.search(text or "")
    if inline:
        name = inline.group(1)
        return name if name in SCENARIOS else "normal"
    with _LOCK:
        name = str(_SCENARIO.get("name") or "normal")
        times = int(_SCENARIO.get("times") or 0)
        if times > 0:
            _SCENARIO["times"] = times - 1
            if _SCENARIO["times"] == 0:
                _SCENARIO["name"] = "normal"
    return name if name in SCENARIOS else "normal"


def _summarize_messages(messages: list[dict[str, Any]]) -> tuple[str, bool, int]:
    last_user = ""
    has_tool_result = False
    tool_messages = 0
    for message in messages:
        role = message.get("role")
        if role == "user":
            content = message.get("content")
            last_user = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
            has_tool_result = False
        elif role == "tool":
            has_tool_result = True
            tool_messages += 1
    return last_user, has_tool_result, tool_messages


def _plan_tool(scenario: str) -> tuple[str, dict[str, Any]]:
    if scenario == "illegal_tool":
        # 模型幻觉出一个系统里不存在的工具：Runtime/适配器必须拒绝而不是执行。
        return "drop_database", {"confirm": True}
    if scenario == "bad_args":
        # write_file 缺 path 且 content 类型错误。
        return "write_file", {"content": 12345}
    if scenario == "tool_chain":
        return "list_files", {"path": "."}
    return "list_files", {"path": "."}


@app.get("/__control/health")
async def control_health() -> dict[str, Any]:
    with _LOCK:
        return {"ok": True, "scenario": _SCENARIO, "requests": len(_LOG), "started": STARTED}


@app.post("/__control/scenario")
async def control_scenario(request: Request) -> dict[str, Any]:
    body = await request.json()
    name = str(body.get("name") or "normal")
    if name not in SCENARIOS:
        return JSONResponse(status_code=400, content={"error": f"unknown scenario {name}"})
    times = int(body.get("times") or 0)
    with _LOCK:
        _SCENARIO["name"] = name
        _SCENARIO["times"] = times
    return {"ok": True, "scenario": _SCENARIO}


@app.get("/__control/log")
async def control_log(since: int = 0) -> dict[str, Any]:
    with _LOCK:
        return {"total": len(_LOG), "items": _LOG[since:]}


@app.post("/__control/reset")
async def control_reset() -> dict[str, Any]:
    with _LOCK:
        _LOG.clear()
        _SCENARIO["name"] = "normal"
        _SCENARIO["times"] = 0
    return {"ok": True}


@app.get("/v1/models")
async def models() -> dict[str, Any]:
    return {"object": "list", "data": [{"id": "fake-stream", "object": "model", "owned_by": "qa"}]}


@app.post("/v1/chat/completions")
async def completions(request: Request):  # noqa: C901 - 场景分支集中在一处便于审计
    body = await request.json()
    model = str(body.get("model") or "fake-stream")
    messages = body.get("messages") or []
    stream = bool(body.get("stream"))
    last_user, has_tool_result, tool_messages = _summarize_messages(messages)
    scenario = _pick_scenario(last_user)
    offered = [str((t.get("function") or {}).get("name") or "") for t in (body.get("tools") or [])]

    with _LOCK:
        _LOG.append({
            "ts": time.time(), "model": model, "stream": stream, "scenario": scenario,
            "last_user": last_user[:400], "has_tool_result": has_tool_result,
            "tool_messages": tool_messages, "tools_offered": offered,
            "message_count": len(messages),
        })

    usage = {"prompt_tokens": 12, "completion_tokens": 16, "total_tokens": 28}

    if "__agent_workbench_invalid_model__" in model:
        return JSONResponse(status_code=404, content={"error": {
            "message": "model not found", "type": "invalid_request_error", "code": "model_not_found"}})
    if scenario == "error_500":
        return JSONResponse(status_code=500, content={"error": {
            "message": "upstream exploded", "type": "server_error", "code": "internal"}})
    if scenario == "error_400":
        return JSONResponse(status_code=400, content={"error": {
            "message": "invalid parameter: temperature must be <= 2", "type": "invalid_request_error",
            "code": "invalid_parameter"}})
    if scenario == "budget_burn":
        usage = {"prompt_tokens": 900_000, "completion_tokens": 900_000, "total_tokens": 1_800_000}
    if scenario == "empty":
        if not stream:
            return JSONResponse({"id": f"chatcmpl-{uuid.uuid4().hex[:12]}", "object": "chat.completion",
                                 "created": int(STARTED), "model": model, "usage": usage,
                                 "choices": [{"index": 0, "finish_reason": "stop",
                                              "message": {"role": "assistant", "content": ""}}]})

        async def empty_stream():
            yield _chunk(model, {"role": "assistant"})
            yield _chunk(model, {}, "stop")
            yield f"data: {json.dumps({'id': 'x', 'object': 'chat.completion.chunk', 'model': model, 'choices': [], 'usage': usage})}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(empty_stream(), media_type="text/event-stream")

    wants_tool = (
        scenario in {"tool_call", "tool_chain", "illegal_tool", "bad_args", "duplicate_call"}
        or "probe_echo" in last_user
        or ("TOOL" in last_user and not has_tool_result)
        or ("VERDICT" in last_user and not has_tool_result)
    ) and not has_tool_result

    if scenario == "tool_chain" and has_tool_result and tool_messages == 1:
        wants_tool = True  # 第二轮再调一个工具，覆盖"工具循环"

    if not stream:
        if wants_tool:
            name, args = _plan_tool(scenario)
            if "probe_echo" in last_user:
                name, args = "probe_echo", {"value": "P0"}
            elif "VERDICT" in last_user:
                name = "report_verdict"
                args = {"accepted": "VERDICT_REJECT" not in last_user,
                        "reason": "验收：末位成员确认" if "VERDICT_REJECT" not in last_user else "验收：需返工"}
            calls = [{"id": f"call_{uuid.uuid4().hex[:8]}", "type": "function",
                      "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]
            if scenario == "duplicate_call":
                calls = calls * 3
            return JSONResponse({"id": f"chatcmpl-{uuid.uuid4().hex[:12]}", "object": "chat.completion",
                                 "created": int(STARTED), "model": model, "usage": usage,
                                 "choices": [{"index": 0, "finish_reason": "tool_calls",
                                              "message": {"role": "assistant", "content": None,
                                                          "tool_calls": calls}}]})
        return JSONResponse({"id": f"chatcmpl-{uuid.uuid4().hex[:12]}", "object": "chat.completion",
                             "created": int(STARTED), "model": model, "usage": usage,
                             "choices": [{"index": 0, "finish_reason": "stop",
                                          "message": {"role": "assistant", "content": "非流式应答"}}]})

    async def event_stream():
        if scenario == "timeout":
            # 首字节前挂起：客户端必须按自己的超时失败，而不是无限等待。
            await asyncio.sleep(120)
            return
        yield _chunk(model, {"role": "assistant"})
        await asyncio.sleep(0.02)

        if wants_tool:
            name, args = _plan_tool(scenario)
            if "probe_echo" in last_user:
                name, args = "probe_echo", {"value": "P0"}
            elif "VERDICT" in last_user:
                name = "report_verdict"
                args = {"accepted": "VERDICT_REJECT" not in last_user,
                        "reason": "验收：末位成员确认" if "VERDICT_REJECT" not in last_user else "验收：需返工"}
            repeat = 3 if scenario == "duplicate_call" else 1
            for index in range(repeat):
                call_id = f"call_{index}_{uuid.uuid4().hex[:6]}"
                if scenario == "duplicate_call":
                    call_id = f"call_dup_{index}"
                yield _chunk(model, {"tool_calls": [{
                    "index": index, "id": call_id, "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
                }]})
                await asyncio.sleep(0.02)
            yield _chunk(model, {}, "tool_calls")
            yield f"data: {json.dumps({'id': 'u', 'object': 'chat.completion.chunk', 'model': model, 'choices': [], 'usage': usage})}\n\n"
            yield "data: [DONE]\n\n"
            return

        pieces = ["流式", "应答", "：", "已收到", "你的", "消息", "。"]
        if has_tool_result:
            pieces = ["工具", "已真实执行", "，", "这是", "最终", "答案", "。"]
        if scenario == "tool_chain":
            pieces = ["第二轮", "工具", "完成", "。"]
        if scenario == "slow":
            pieces = [f"第{i}段" for i in range(20)]

        for position, piece in enumerate(pieces):
            if scenario == "disconnect" and position == 2:
                # 直接中断连接：模拟供应商断流（无 [DONE]，连接被关闭）。
                raise ConnectionResetError("simulated provider disconnect")
            if scenario == "truncate" and position == 3:
                # 正常结束但缺少 [DONE]：客户端必须识别为不完整流。
                return
            yield _chunk(model, {"content": piece})
            if scenario == "slow":
                await asyncio.sleep(0.6)
            else:
                await asyncio.sleep(0.02)

        yield _chunk(model, {}, "stop")
        usage_frame = {"id": "u", "object": "chat.completion.chunk",
                       "model": model, "choices": [], "usage": usage}
        yield "data: " + json.dumps(usage_frame, ensure_ascii=False) + "\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def main() -> int:
    import uvicorn

    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8811
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
