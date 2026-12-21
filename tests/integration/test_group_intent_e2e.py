"""群组结构化意图 E2E（D-2 最小闭环，真实 HTTP/SSE + 真实 AppService/SQLite）。

链路：建群（handoff=task）→ 设置结构化成员意图 → 首棒模型调用
report_intent(need_info) → 群组/协作暂停且不派下一棒 → 人工 resume →
open 信号 resolve → 自动续派下一棒并完成。
"""

from __future__ import annotations

import asyncio
import json

import pytest

from tests._harness_e2e import MockLLMServer, build_service

STRUCTURED_A = {
    "role": "审查者",
    "goal": "审查需求并列出缺口",
    "scope": "只读需求与代码，不改文件",
    "done_criteria": "列出可执行缺口清单或明确通过",
    "handoff_rule": "交接给修复者",
}
STRUCTURED_B = {
    "role": "修复者",
    "goal": "按缺口清单完成修复",
    "scope": "只改实现文件",
    "done_criteria": "缺口清单全部关闭且有验证结果",
    "handoff_rule": "交接给审查者复核",
}


async def _wait_for(predicate, *, timeout: float = 15.0, label: str = "condition"):
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        value = predicate()
        if value:
            return value
        await asyncio.sleep(0.05)
    raise TimeoutError(f"等待超时：{label}")


@pytest.mark.asyncio
async def test_group_intent_need_info_pauses_then_resume_continues(tmp_path, monkeypatch):
    server = MockLLMServer("report_intent_need_info")
    service, model, s1, events = build_service(
        tmp_path, monkeypatch, base_url=server.base_url, workspace=tmp_path,
        permissions={"read": True},
    )
    group_id = ""
    try:
        s2 = service.create_session(
            name="e2e-2", model_config_id=model.id,
            workspace_path=str(tmp_path), permissions={"read": True},
        )
        group = await service.create_group(
            name="意图E2E", objective="审查并修复需求缺口",
            member_session_ids=[s1.id, s2.id],
            workspace_path=str(tmp_path), handoff="task", max_rounds=1,
        )
        group_id = group.id
        # create_group 返回后到下一个 await 之前同步写入意图：首棒构建 agent 时必已生效。
        service.set_member_intents(group.id, {s1.id: STRUCTURED_A, s2.id: STRUCTURED_B})

        # 1) 首棒调用 report_intent(need_info) → 群组/协作暂停
        paused = await _wait_for(
            lambda: service.repo.groups.get(group.id)
            if service.repo.groups.get(group.id).status == "paused" else None,
            label="group paused by need_info",
        )
        assert paused.auto_relay is False
        collab = service.repo.collaborations.get(group.collaboration_id)
        assert collab is not None and collab.status == "paused"
        # 等首棒轮次真正结束（工具调用后的第二次模型请求完成）
        turn1 = await _wait_for(
            lambda: next(
                (t for t in service.repo.turns.list_by_session(s1.id) if t.status == "completed"),
                None,
            ),
            label="s1 turn completed",
        )
        assert turn1.status == "completed"
        signal = service.repo.groups.open_intent_signal(group.id)
        assert signal is not None
        assert signal["kind"] == "need_info"
        assert signal["reason"] == "请补充验收口径"
        assert signal["session_id"] == s1.id
        assert signal["scope"] == "group"
        assert service.repo.groups.list_intent_signals(group.id, scope="collab") == []
        # 时间线写入 intent 系统消息
        detail = service.group_detail(group.id)
        assert any(s["kind"] == "need_info" for s in detail["intent_signals"])
        # 协作列表读模型：带 intent_signals / open_intent_signal（群组信号 scope=group 不混入）
        collab_rows = service.services.collaboration.list_collaborations(session_id=s1.id)
        collab_row = next(c for c in collab_rows if c["id"] == group.collaboration_id)
        assert collab_row["intent_signals"] == []
        assert collab_row["open_intent_signal"] is None
        # 暂停后不得自动派下一棒
        await asyncio.sleep(0.3)
        assert service.repo.turns.list_by_session(s2.id) == []
        assert service.repo.deliveries.pending_count(s2.id) == 0

        # 2) 人工 resume → resolve 信号并续派下一棒
        await service.resume_group(group.id)
        resumed = service.repo.groups.get(group.id)
        assert resumed.status == "active" and resumed.auto_relay is True
        assert service.repo.groups.list_intent_signals(group.id, status="open") == []
        resolved = service.repo.groups.list_intent_signals(group.id)[0]
        assert resolved["status"] == "resolved" and resolved["resolved_by"] == "user"

        # 3) 续跑：第二棒自动执行并完成
        turn2 = await _wait_for(
            lambda: next(
                (t for t in service.repo.turns.list_by_session(s2.id) if t.status == "completed"),
                None,
            ),
            label="s2 turn completed after resume",
        )
        assert turn2.status == "completed"
        assert server.request_count >= 3, "首棒两请求 + 续跑第二棒至少一请求"
        # 首棒真实 HTTP 请求确实带结构化意图注入与 report_intent 工具
        first_payload = json.dumps(server.requests[0], ensure_ascii=False)
        assert "审查需求并列出缺口" in first_payload
        assert "列出可执行缺口清单或明确通过" in first_payload
        assert "report_intent" in first_payload
    finally:
        if group_id:
            try:
                service.stop_group(group_id)
            except Exception:  # noqa: BLE001 - 测试清理不掩盖断言失败
                pass
        server.stop()
        await service.shutdown()