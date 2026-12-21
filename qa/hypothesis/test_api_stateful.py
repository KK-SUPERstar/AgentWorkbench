"""Hypothesis 有状态 API 测试：会话生命周期 + 消息隔离。

覆盖用户真实会做的事：建会话 → 发消息 → 改名 → 归档 → 解档 → 删除，
并在每条规则后校验不变量。任何一步产生 5xx 都算失败。

注意：这是**真实后端**（真 DB、真事件总线、真 worker），模型是 Fake LLM，
所以每条 send 都要等会话回到稳定态，示例数必须克制。
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from hypothesis import Phase, settings
from hypothesis import strategies as st
from hypothesis.stateful import (
    RuleBasedStateMachine,
    invariant,
    precondition,
    rule,
    run_state_machine_as_test,
)

from harness.api import Api, ApiError

pytestmark = pytest.mark.usefixtures("env")

STABLE = {"idle", "failed", "paused", "ended"}


class SessionMachine(RuleBasedStateMachine):
    """一个会话从创建到删除的完整生命周期。"""

    def __init__(self, api: Api, env: dict) -> None:
        super().__init__()
        self.api = api
        self.deleted = False
        self.archived = False
        self.name = "stateful"
        self.workspace = Path(env["workspaces"]) / f"stateful-{uuid.uuid4().hex[:8]}"
        self.workspace.mkdir(parents=True, exist_ok=True)
        model = api.post("/models", {
            "display_name": "stateful model",
            "provider": "custom",
            "base_url": env["fake_llm_url"],
            "model_id": "fake-stream",
            "api_key": "qa-key",
            "timeout_s": 30,
            "params": {"temperature": 0},
        })
        agent = api.post("/agents", {
            "name": f"stateful agent {uuid.uuid4().hex[:6]}",
            "model_config_id": model["id"],
            "role": "worker",
            "permissions": {"read": True},
        })
        session = api.post("/sessions", {
            "name": self.name,
            "model_config_id": model["id"],
            "agent_id": agent["id"],
            "workspace_path": str(self.workspace),
            "permissions": {"read": True},
            "context_kind": "direct",
        })
        self.sid = session["id"]
        self.sent: list[str] = []

    # ---------------------------------------------------------------- rules
    @precondition(lambda self: not self.deleted)
    @rule(text=st.text(alphabet="abcdefghij 中文测试", min_size=0, max_size=12))
    def send(self, text: str) -> None:
        if self.archived:
            status = self.api.status_of("POST", f"/sessions/{self.sid}/messages", json={"text": text})
            assert 400 <= status < 500, f"归档会话仍接受消息：{status}"
            return
        self.api.send(self.sid, f"[[S:normal]] {text}")
        session = self.api.wait_session_idle(self.sid, timeout=60)
        assert session["status"] in STABLE, session["status"]
        self.sent.append(text)
        # 消息必须回读得到，且不串到别的会话
        contents = [str(m.get("content") or "") for m in self.api.messages(self.sid)]
        assert any("流式应答" in c for c in contents), contents[-3:]

    @precondition(lambda self: not self.deleted)
    @rule(new_name=st.text(alphabet="abcxyz", min_size=1, max_size=8))
    def rename(self, new_name: str) -> None:
        self.api.patch(f"/sessions/{self.sid}", {"name": new_name})
        assert self.api.get(f"/sessions/{self.sid}")["name"] == new_name
        self.name = new_name

    @precondition(lambda self: not self.deleted and not self.archived)
    @rule()
    def archive(self) -> None:
        self.api.post(f"/sessions/{self.sid}/archive")
        self.archived = True
        assert self.api.get(f"/sessions/{self.sid}")["archived"] is True

    @precondition(lambda self: self.archived and not self.deleted)
    @rule()
    def unarchive(self) -> None:
        self.api.post(f"/sessions/{self.sid}/unarchive")
        self.archived = False
        assert self.api.get(f"/sessions/{self.sid}")["archived"] is False

    @precondition(lambda self: not self.deleted)
    @rule()
    def delete(self) -> None:
        self.api.delete(f"/sessions/{self.sid}")
        self.deleted = True
        status = self.api.status_of("GET", f"/sessions/{self.sid}")
        assert status == 404, f"删除后仍可读到会话：{status}"

    @precondition(lambda self: self.deleted)
    @rule()
    def nothing_left_to_do(self) -> None:
        """删除是终态：保留一条空规则，让状态机始终有合法迁移可走。"""
        assert self.api.status_of("GET", f"/sessions/{self.sid}") == 404

    # ----------------------------------------------------------- invariants
    @invariant()
    def status_is_known(self) -> None:
        if self.deleted:
            return
        status = self.api.get(f"/sessions/{self.sid}")["status"]
        assert status in {"idle", "queued", "running", "tool", "paused", "failed", "ended"}, status

    @invariant()
    def messages_stay_inside_session(self) -> None:
        if self.deleted or not self.sent:
            return
        rows = self.api.messages(self.sid)
        assert all(m.get("session_id") in (None, self.sid) for m in rows), "消息串到其他会话"


def test_session_lifecycle_stateful(api: Api, env: dict) -> None:
    # 网络型状态机不做 shrinking：每次收缩都要重放真实轮次，代价以分钟计，
    # 失败用例的 trace 已经足够定位；这里只生成不复现收缩。
    # 注意：settings 必须传给 run_state_machine_as_test，套在外层函数上不生效。
    run_state_machine_as_test(
        lambda: SessionMachine(api, env),
        settings=settings(
            max_examples=3,
            stateful_step_count=5,
            deadline=None,
            phases=[Phase.generate],
            derandomize=True,
        ),
    )


def test_deleted_session_returns_404_and_stops_accepting(api: Api, env: dict) -> None:
    """确定性补充：删除后的每个入口都必须 404，而不是 500 或静默成功。"""
    machine = SessionMachine(api, env)
    machine.api.delete(f"/sessions/{machine.sid}")
    for method, path in (
        ("GET", f"/sessions/{machine.sid}"),
        ("GET", f"/sessions/{machine.sid}/messages"),
        ("GET", f"/sessions/{machine.sid}/tool-calls"),
        ("GET", f"/sessions/{machine.sid}/context"),
    ):
        status = api.status_of(method, path)
        assert status == 404, f"{method} {path} -> {status}"
    with pytest.raises(ApiError) as excinfo:
        api.send(machine.sid, "删除后发消息")
    assert 400 <= excinfo.value.status < 500, excinfo.value.status
