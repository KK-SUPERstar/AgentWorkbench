"""R2.2 batch 2 — TaskService behaviour and facade delegation.

The domain is exercised against a recording fake so the assertions are about
policy (validation, participant order, budget gate, collaboration fan-out)
rather than about SQLite.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from agent_workbench.application.service import AppService
from agent_workbench.application.services import TaskService
from agent_workbench.domain.entities import ModelConfig
from agent_workbench.runtime.events import EventBus
from agent_workbench.storage.database import Database
from agent_workbench.storage.migrations import apply_migrations
from agent_workbench.storage.repositories import Repository


@pytest.fixture()
def repo(tmp_path):
    db = Database(tmp_path / "tasks.db")
    apply_migrations(db)
    return Repository(db)


class FakeTasks:
    def __init__(self, task=None):
        self.task = task
        self.created: list[tuple[object, list[str]]] = []
        self.status_calls: list[tuple[str, str, dict]] = []

    def create(self, task, participants):
        self.created.append((task, participants))
        return task

    def get(self, task_id):
        return self.task

    def list(self, status=None, session_id=None, limit=None):
        return [self.task] if self.task else []

    def sessions(self, task_id):
        return ["s1", "s2"]

    def usage(self, task_id):
        return {"input_tokens": 1}

    def turns(self, task_id):
        return ["t1"]

    def set_status(self, task_id, status, **kwargs):
        self.status_calls.append((task_id, status, kwargs))
        return self.task


def _task(**progress):
    return SimpleNamespace(
        id="task-1", title="T", status="running", progress=progress, owner_session_id="s1",
    )


def _ok(*_args, **_kwargs):
    return SimpleNamespace(id="task-1", status="running")


async def _async_ok(*_args, **_kwargs):
    return SimpleNamespace(id="task-1", status="running")


def _service(task=None, collabs=(), budget_report=None):
    tasks = FakeTasks(task)
    repo = SimpleNamespace(
        tasks=tasks,
        collaborations=SimpleNamespace(by_task=lambda tid: list(collabs)),
        budget=SimpleNamespace(list=lambda tid: [{"kind": "turn"}]),
        deliveries=SimpleNamespace(list_by_task=lambda tid: ["d1"]),
        sessions=SimpleNamespace(get=lambda sid: SimpleNamespace(id=sid)),
    )
    runtime = SimpleNamespace(
        paused=[], resumed=[], stopped=[], extended=[], removed=[],
        pause_collaboration=lambda cid: runtime.paused.append(cid),
        stop_collaboration=lambda cid, reason: runtime.stopped.append((cid, reason)),
        budget=SimpleNamespace(evaluate=lambda tid: budget_report),
    )

    async def resume_collaboration(cid):
        runtime.resumed.append(cid)

    async def resume_task_with_budget(tid, percent=50):
        runtime.extended.append((tid, percent))
        return _ok()

    async def resume_task_without_budget(tid):
        runtime.removed.append(tid)
        return _ok()

    runtime.resume_collaboration = resume_collaboration
    runtime.resume_task_with_budget = resume_task_with_budget
    runtime.resume_task_without_budget = resume_task_without_budget
    return TaskService(repo=repo, runtime=runtime), tasks, runtime


def test_create_task_orders_owner_first_and_trims_title():
    service, tasks, _ = _service()

    task = service.create_task(
        title="  修复登录  ", goal="g", owner_session_id="s1", session_ids=["s2", "s3"],
    )

    assert task.title == "修复登录"
    assert task.status == "draft"
    assert tasks.created[0][1] == ["s1", "s2", "s3"]


@pytest.mark.parametrize("title", ["", "   ", "\n\t"])
def test_create_task_rejects_blank_title(title):
    service, tasks, _ = _service()

    with pytest.raises(ValueError, match="任务标题不能为空"):
        service.create_task(title=title)
    assert tasks.created == []


def test_pause_task_fans_out_only_to_running_collaborations():
    collabs = [
        SimpleNamespace(id="c1", status="running"),
        SimpleNamespace(id="c2", status="paused"),
        SimpleNamespace(id="c3", status="completed"),
    ]
    service, tasks, runtime = _service(_task(), collabs)

    service.pause_task("task-1", "手动暂停")

    assert runtime.paused == ["c1"]
    assert tasks.status_calls[0][1] == "paused"
    progress = tasks.status_calls[0][2]["progress"]
    assert progress["last_pause_reason"] == "手动暂停"
    assert "recovery_required" not in progress


def test_cancel_task_stops_running_and_paused_and_marks_finished():
    collabs = [
        SimpleNamespace(id="c1", status="running"),
        SimpleNamespace(id="c2", status="paused"),
        SimpleNamespace(id="c3", status="completed"),
    ]
    service, tasks, runtime = _service(_task(), collabs)

    service.cancel_task("task-1", "用户取消")

    assert runtime.stopped == [("c1", "用户取消"), ("c2", "用户取消")]
    _, status, kwargs = tasks.status_calls[0]
    assert status == "cancelled" and kwargs["finished"] is True
    assert kwargs["progress"]["cancel_reason"] == "用户取消"


def test_resume_blocked_without_budget_action_explains_choices():
    service, tasks, _ = _service(
        _task(budget_blocked=True),
        budget_report=SimpleNamespace(reason=lambda: "预算已用尽"),
    )

    with pytest.raises(ValueError, match="预算已用尽；请选择追加预算、解除限制或结束任务"):
        asyncio.run(service.resume_task("task-1"))
    assert tasks.status_calls == []


def test_resume_routes_budget_actions_to_runtime():
    service, tasks, runtime = _service(_task(budget_blocked=True))

    asyncio.run(service.resume_task("task-1", budget_action="extend", budget_percent=80))
    asyncio.run(service.resume_task("task-1", budget_action="remove"))

    assert runtime.extended == [("task-1", 80)]
    assert runtime.removed == ["task-1"]
    assert tasks.status_calls == []


def test_resume_cancel_action_delegates_to_cancel_task():
    service, tasks, _ = _service(_task(budget_blocked=True))

    asyncio.run(service.resume_task("task-1", budget_action="cancel"))

    assert tasks.status_calls[0][1] == "cancelled"
    assert tasks.status_calls[0][2]["progress"]["cancel_reason"] == "用户因预算超限结束任务"


def test_resume_rejects_unknown_budget_action():
    service, _, _ = _service(_task(budget_blocked=True))

    with pytest.raises(ValueError, match="未知预算处理动作：hack"):
        asyncio.run(service.resume_task("task-1", budget_action="hack"))


def test_resume_without_budget_restarts_paused_collaborations():
    collabs = [SimpleNamespace(id="c1", status="paused"), SimpleNamespace(id="c2", status="running")]
    service, tasks, runtime = _service(_task(), collabs)

    asyncio.run(service.resume_task("task-1"))

    assert runtime.resumed == ["c1"]
    assert tasks.status_calls[0][1] == "running"


def test_tasks_needing_recovery_filters_terminal_states():
    pending = _task(recovery_required=True)
    done = SimpleNamespace(id="t2", status="completed", progress={"recovery_required": True})
    cancelled = SimpleNamespace(id="t3", status="cancelled", progress={"recovery_required": True})
    service = TaskService(
        repo=SimpleNamespace(tasks=SimpleNamespace(list=lambda limit=None: [pending, done, cancelled])),
        runtime=SimpleNamespace(),
    )

    assert [t.id for t in service.tasks_needing_recovery()] == ["task-1"]


def test_facade_delegates_task_surface(repo):
    model = ModelConfig(
        id="m1", display_name="Test", provider="deepseek",
        base_url="https://api.deepseek.com", model_id="deepseek-v4-pro",
    )
    repo.models.create(model)
    service = AppService(
        repo=repo,
        credentials=SimpleNamespace(),
        conversations=SimpleNamespace(),
        event_bus=EventBus(),
        runtime=SimpleNamespace(index_builder=SimpleNamespace(state_for=lambda ws: {"phase": "idle"})),
        memory=SimpleNamespace(),
    )
    calls: list[str] = []
    task_service = service.services.task
    task_service.create_task = lambda **kw: calls.append(f"create:{kw['title']}") or "task"
    # Defaults live on TaskService only; the facade no longer copies them, so
    # these spies mirror the service signature instead of a facade default.
    task_service.pause_task = lambda tid, reason="用户暂停任务": calls.append(f"pause:{tid}:{reason}") or "task"
    task_service.cancel_task = lambda tid, reason="用户取消任务": calls.append(f"cancel:{tid}:{reason}") or "task"

    assert service.create_task(title="T") == "task"
    assert service.pause_task("task-1") == "task"
    assert service.cancel_task("task-1") == "task"

    assert calls == ["create:T", "pause:task-1:用户暂停任务", "cancel:task-1:用户取消任务"]

