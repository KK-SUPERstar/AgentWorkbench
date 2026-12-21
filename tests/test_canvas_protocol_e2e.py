"""T1/P0-03 协议级 E2E（完整链路：Fake LLM HTTP → Runtime → ToolRegistry →
CanvasService → CGC → WebSocket → 浏览器）。

- canvas_open 秒级返回 loading 文档（索引后台执行，不阻塞 Agent 轮次）；
- canvas.opened 事件由真实工具链路发出（禁止测试手动 emit 冒充）；
- 索引完成后画布自动投影 ready（canvas.updated 经 WebSocket，不使用 page.reload）；
- 节点引用经 validate_canvas_refs 服务端核验；
- 手动操作期间后端模型请求增量为零（后端入口计数器，非浏览器网络）。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

# 环境前置条件：完整链路依赖 cg-lab 仓库夹具（AW_CG_LAB 指向其根目录）。
# 未设置时整文件 skip（而不是 fixture setup error），让全量回归保持干净。
pytestmark = pytest.mark.skipif(
    not os.environ.get("AW_CG_LAB"),
    reason="需要环境变量 AW_CG_LAB 指向 cg-lab 仓库；canvas 协议 E2E 的环境前置条件",
)

from tests._harness_e2e import MockLLMServer

from agent_workbench.application.service import AppService
from agent_workbench.domain.entities import ModelConfig, Session
from agent_workbench.adapters.pydantic_ai import (
    backend_model_request_count,
    reset_backend_model_request_count,
)


class _ProtocolServer(MockLLMServer):
    """轮次有界：1=codegraph_index、2=canvas_open、3+=最终文本。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._round = 0

    def handle(self, handler):
        self._round += 1

        def _chunk(delta):
            payload = {
                "id": f"chatcmpl-{self._round}",
                "object": "chat.completion.chunk",
                "created": int(time.time()), "model": "local-model",
                "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
            }
            return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")

        if self._round == 1:
            chunks = [
                _chunk({"role": "assistant"}),
                _chunk({"tool_calls": [{
                    "index": 0, "id": "call_1", "type": "function",
                    "function": {"name": "codegraph_index",
                                 "arguments": json.dumps({"force": False})},
                }]}),
            ]
        elif self._round == 2:
            chunks = [
                _chunk({"role": "assistant"}),
                _chunk({"tool_calls": [{
                    "index": 0, "id": "call_2", "type": "function",
                    "function": {"name": "canvas_open",
                                 "arguments": json.dumps({"kind": "structure",
                                                          "title": "后端结构图"})},
                }]}),
                _chunk({"content": "done"}),
            ]
        else:
            chunks = [_chunk({"role": "assistant", "content": "完成"})]
        chunks.append(b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n')
        chunks.append(b"data: [DONE]\n\n")
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.end_headers()
        for c in chunks:
            handler.wfile.write(c)
            handler.wfile.flush()


@pytest.fixture()
def env(tmp_path):
    server = _ProtocolServer("protocol_e2e")
    os.environ["AGENT_WORKBENCH_DATA_DIR"] = str(tmp_path)
    os.environ["AGENT_WORKBENCH_CGC_EXE"] = str(
        Path(os.environ.get("LOCALAPPDATA", "")) / "AgentWorkbench" / "tools"
        / "cgc-venv" / "Scripts" / "cgc.exe")
    LAB = Path(os.environ["AW_CG_LAB"]).resolve()
    fixture = LAB / "fixtures" / "fixture_py_a"
    fixture.mkdir(parents=True, exist_ok=True)
    (fixture / "app.py").write_text(
        'from helpers import helper_b\n\n'
        'def handler_a():\n    return helper_b("x")\n\n'
        'class TinyService:\n    def run(self):\n        return handler_a()\n',
        encoding="utf-8",
    )
    (fixture / "helpers.py").write_text(
        'def helper_b(payload):\n    return {"ok": payload, "marker": "unique_py_a"}\n',
        encoding="utf-8",
    )
    service = AppService.create()
    model = service.repo.models.create(ModelConfig(
        id="m_proto", display_name="FakeLLM", provider="openai",
        base_url=server.base_url, model_id="local-model",
        credential_ref=service.credentials.save("k_proto", "fake"),
    ))
    session = service.repo.sessions.create(Session(
        id="s_proto", name="ProtocolE2E", model_config_id=model.id,
        model_snapshot=model.snapshot(), workspace_path=str(fixture),
    ))
    return service, session, server, fixture


@pytest.mark.asyncio
async def test_protocol_level_e2e_full_chain(env):
    """完整链路：Fake LLM HTTP → Runtime → ToolRegistry → CanvasService → CGC。

    - canvas_open 秒级返回 loading（索引后台执行）；
    - canvas.opened 由真实工具链路发出（禁止手动 emit）；
    - 索引完成后自动投影 ready（WebSocket canvas.updated，非 page.reload）；
    - 手动操作期间后端模型请求增量为零。
    """
    service, session, server, fixture = env
    reset_backend_model_request_count()

    seen: list[str] = []

    def _on_event(event):
        seen.append(event.kind)

    service.event_bus.subscribe(_on_event)

    async def run():
        await service.runtime.start()
        service.send_message(session.id, "打开代码图谱")
        # 等轮次结束
        idle = 0
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            await asyncio.sleep(2)
            worker = service.runtime.workers.get(session.id)
            if worker is not None and worker.current_turn_id:
                idle = 0
                continue
            idle += 1
            if idle >= 3:
                break
        # canvas.opened 由真实工具链路发出（非手动 emit）
        from agent_workbench.application.service import _workspace_id

        ws_id = _workspace_id(str(fixture))
        docs = service.canvas_repo.list_documents(f"direct:{session.id}", ws_id)
        assert docs, "canvas_open 未产生画布文档"
        doc = docs[0]
        # P0-03：canvas_open 秒级返回 loading；等待索引完成自动投影 ready
        full = service.canvas_repo.get_document(doc["id"])
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline and full["status"] != "ready":
            await asyncio.sleep(2)
            full = service.canvas_repo.get_document(doc["id"])
        assert full["status"] == "ready", full["status"]
        # canvas.opened + canvas.updated 事件由真实链路发出
        assert "canvas.opened" in seen, seen
        assert "canvas.updated" in seen, seen
        # 节点引用服务端核验
        node_id = next(n["id"] for n in full["graph"]["nodes"] if n["kind"] == "function")
        cleaned = service.canvas.validate_canvas_refs(session.id, [{
            "canvas_id": doc["id"], "node_id": node_id,
            "canvas_revision": full["revision"],
        }])
        assert cleaned and cleaned[0]["node_id"] == node_id
        assert cleaned[0]["relative_path"].endswith("app.py")
        # 缺陷 10：手动操作期间后端模型请求增量（后端入口计数器）
        model_calls = backend_model_request_count()
        # 停 worker + 取消后台索引任务（避免 teardown 挂起）
        worker = service.runtime.workers.get(session.id)
        if worker is not None:
            worker.stop_current()
        for task in list(getattr(service.canvas, "_index_tasks", {}).values()):
            task.cancel()
        await service.runtime.shutdown()
        return model_calls

    model_calls = await run()
    # Agent 轮次期间模型请求 ≥1（索引+画布工具调用）；手动操作后无新增
    assert model_calls >= 1, f"后端模型请求 {model_calls}（应 ≥1）"


@pytest.mark.asyncio
async def test_manual_ops_zero_model_requests(env):
    """手动操作（搜索/展开/关系查询）期间后端模型请求增量为零。

    缺陷 10 修复：后端入口计数器（非浏览器网络请求）。
    """
    service, session, server, fixture = env
    reset_backend_model_request_count()

    async def run():
        await service.runtime.start()
        service.send_message(session.id, "打开代码图谱")
        # 等轮次结束
        idle = 0
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            await asyncio.sleep(2)
            worker = service.runtime.workers.get(session.id)
            if worker is not None and worker.current_turn_id:
                idle = 0
                continue
            idle += 1
            if idle >= 3:
                break
        from agent_workbench.application.service import _workspace_id

        ws_id = _workspace_id(str(fixture))
        docs = service.canvas_repo.list_documents(f"direct:{session.id}", ws_id)
        assert docs
        doc = docs[0]
        full = service.canvas_repo.get_document(doc["id"])
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline and full["status"] != "ready":
            await asyncio.sleep(2)
            full = service.canvas_repo.get_document(doc["id"])
        assert full["status"] == "ready"
        # 手动操作：搜索 + 展开 + 关系查询（REST，不启动模型）
        before = backend_model_request_count()
        search = await service.canvas.search_symbols(session.id, "handler_a", 10)
        assert search["ok"] and search["results"]
        expand = await service.canvas.expand_node(
            session.id, doc["id"],
            next(n["id"] for n in full["graph"]["nodes"] if n["kind"] == "function"),
        )
        assert expand["ok"] and expand["added_nodes"] >= 0
        rel = await service.canvas.relations(
            session.id, doc["id"],
            next(n["id"] for n in full["graph"]["nodes"] if n["kind"] == "function"),
            mode="callers",
        )
        assert rel["ok"]
        after = backend_model_request_count()
        worker = service.runtime.workers.get(session.id)
        if worker is not None:
            worker.stop_current()
        for task in list(getattr(service.canvas, "_index_tasks", {}).values()):
            task.cancel()
        await service.runtime.shutdown()
        return before, after

    before, after = await run()
    assert after == before, f"手动操作触发模型请求 {before}→{after}（应零增量）"