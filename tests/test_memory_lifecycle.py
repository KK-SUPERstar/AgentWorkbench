"""Memory M0 lifecycle tests: workgroup leave, inheritance, deletion modes,
restart recovery. Real AppService + tmp_path + real SQLite; external I/O mocked.
"""

from __future__ import annotations

import pathlib

import pytest

from agent_workbench.application.service import AppService
from agent_workbench.domain.entities import ModelConfig
from agent_workbench.utils.ids import new_id


def _make_service(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> AppService:
    monkeypatch.setenv("AGENT_WORKBENCH_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    return AppService.create()


def _api_model(service: AppService) -> ModelConfig:
    return service.save_model(
        ModelConfig("", "Test", "custom", "http://127.0.0.1:0/v1", "local"),
        api_key="local-test",
    )


def _seed_entry(service: AppService, space_id: str, title: str, content: str) -> dict:
    return service.repo.memory.entries.create({
        "id": new_id("ment"),
        "space_id": space_id,
        "kind": "note",
        "title": title,
        "content": content,
        "source": "user",
        "contributed_session_id": None,
        "content_hash": None,
        "lineage_id": None,
    })


# 10. 退出工作组：读取被撤销，历史条目仍在 -----------------------------------
@pytest.mark.asyncio
async def test_leave_workgroup_revokes_read_keeps_history(tmp_path, monkeypatch):
    service = _make_service(tmp_path, monkeypatch)
    try:
        model = _api_model(service)
        session = service.create_session(name="S1", model_config_id=model.id)
        wg = service.ensure_memory_space("workgroup", owner_id="wg-1")
        entry = _seed_entry(service, wg["id"], "共享条目", "工作组历史内容")
        service.add_workgroup_member(wg["id"], session.id)
        service.grant_memory_access(session.id, wg["id"], "read", "persistent")

        context = await service.memory_context(session_id=session.id)
        assert "工作组历史内容" in context

        service.remove_workgroup_member(wg["id"], session.id)
        context = await service.memory_context(session_id=session.id)
        assert "工作组历史内容" not in context

        # History entry preserved in the workgroup space.
        assert service.repo.memory.entries.get(entry["id"]) is not None
        assert service.list_workgroup_members(wg["id"], active_only=True) == []
    finally:
        await service.shutdown()


# 11. 新成员继承：授权后可读继承条目，lineage 记录存在 ------------------------
@pytest.mark.asyncio
async def test_inherit_entries_with_lineage(tmp_path, monkeypatch):
    service = _make_service(tmp_path, monkeypatch)
    try:
        model = _api_model(service)
        owner = service.create_session(name="Owner", model_config_id=model.id)
        heir = service.create_session(name="Heir", model_config_id=model.id)
        project = service.ensure_memory_space("project")
        source = _seed_entry(service, project["id"], "源条目", "可被继承的内容")
        heir_space = service.ensure_memory_space("session", owner_id=heir.id)

        result = await service.inherit_memory_entries(
            project["id"], heir_space["id"], mode="inherit", actor_session=heir.id,
        )
        assert result["copied"] == 1
        inherited = service.repo.memory.entries.get(result["entries"][0])
        assert inherited["lineage_id"] == source["id"]

        service.grant_memory_access(heir.id, heir_space["id"], "read", "persistent")
        context = await service.memory_context(session_id=heir.id)
        assert "可被继承的内容" in context
    finally:
        await service.shutdown()


@pytest.mark.asyncio
async def test_inherit_rejects_archived_target_space(tmp_path, monkeypatch):
    service = _make_service(tmp_path, monkeypatch)
    try:
        model = _api_model(service)
        owner = service.create_session(name="Owner", model_config_id=model.id)
        project = service.ensure_memory_space("project")
        _seed_entry(service, project["id"], "源条目", "内容")
        target = service.ensure_memory_space("session", owner_id=owner.id)
        service.archive_memory_space(target["id"])
        with pytest.raises(ValueError, match="已归档"):
            await service.inherit_memory_entries(project["id"], target["id"], mode="inherit")
        assert service.list_memory_entries(target["id"]) == []
    finally:
        await service.shutdown()


# 12. 删除会话三选一 ---------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["keep", "purge_session_only", "purge_all"])
async def test_delete_session_memory_modes(tmp_path, monkeypatch, mode):
    service = _make_service(tmp_path, monkeypatch)
    try:
        model = _api_model(service)
        victim = service.create_session(name="Victim", model_config_id=model.id)
        peer = service.create_session(name="Peer", model_config_id=model.id)
        project = service.ensure_memory_space("project")
        _seed_entry(service, project["id"], "共享", "项目共享内容")

        own_space = service.ensure_memory_space("session", owner_id=victim.id)
        own_entry = await service.upsert_memory_entry(
            own_space["id"], "私人", "会话专属内容",
            source="auto", contributed_session_id=victim.id,
        )
        service.grant_memory_access(victim.id, project["id"], "read", "persistent")

        await service.delete_session(victim.id, memory_mode=mode)

        remaining_own = service.repo.memory.entries.get(own_entry["id"])
        victim_grants = service.list_memory_grants(session_id=victim.id)
        shared = service.repo.memory.entries.list_active(project["id"])
        space = service.repo.memory.spaces.find("session", owner_id=victim.id)

        # Shared project memory is never touched.
        assert any(e["content"] == "项目共享内容" for e in shared)

        if mode == "keep":
            assert remaining_own is not None
            assert victim_grants
            assert space is not None and space["status"] == "active"
        else:
            assert remaining_own is None
            assert victim_grants == []
            if mode == "purge_session_only":
                assert space is not None and space["status"] == "active"
            else:  # purge_all
                assert space is not None and space["status"] == "archived"

        # Peer session and its view of shared memory are unaffected.
        assert service.get_session(peer.id) is not None
    finally:
        await service.shutdown()


# 13. 重启恢复：条目 / 授权 / 审计均持久化 -----------------------------------
@pytest.mark.asyncio
async def test_restart_persists_grants_entries_and_audit(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WORKBENCH_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    service1 = AppService.create()
    model = _api_model(service1)
    session = service1.create_session(name="S1", model_config_id=model.id)
    project = service1.ensure_memory_space("project")
    _seed_entry(service1, project["id"], "条目", "重启后仍在的内容")
    service1.grant_memory_access(session.id, project["id"], "read", "persistent")
    await service1.memory_context(session_id=session.id)
    await service1.shutdown()

    service2 = AppService.create()
    try:
        context = await service2.memory_context(session_id=session.id)
        assert "重启后仍在的内容" in context
        grants = service2.list_memory_grants(session_id=session.id)
        assert grants and grants[0]["space_id"] == project["id"]
        logs = service2.list_memory_access_log(session_id=session.id)
        assert any(log["action"] in ("inject", "denied") for log in logs)
    finally:
        await service2.shutdown()


# 14. 撤销 / 过期清理返回真实受影响行数 --------------------------------------
@pytest.mark.asyncio
async def test_revoke_and_prune_report_affected_rows(tmp_path, monkeypatch):
    service = _make_service(tmp_path, monkeypatch)
    try:
        model = _api_model(service)
        session = service.create_session(name="S1", model_config_id=model.id)
        project = service.ensure_memory_space("project")
        service.grant_memory_access(session.id, project["id"], "read", "persistent")
        timed = service.grant_memory_access(
            session.id, project["id"], "write", "timed", ttl_seconds=1
        )

        revoked = service.revoke_memory_access(grant_id=timed["id"])
        assert revoked == 1
        assert service.revoke_memory_access(grant_id=timed["id"]) == 0

        # Force the remaining grant to look expired, then prune it.
        service.repo.db.execute(
            "UPDATE memory_grants SET expires_at=? WHERE id=?",
            ("2000-01-01T00:00:00.000+00:00", service.list_memory_grants(
                session_id=session.id)[0]["id"]),
        )
        assert service.prune_expired_memory_grants() == 1
        assert service.prune_expired_memory_grants() == 0
    finally:
        await service.shutdown()
