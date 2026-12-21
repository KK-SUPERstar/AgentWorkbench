"""Hypothesis 测试公共装置：真实迁移的临时库 + 运行中的隔离后端。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

try:  # Hypothesis 是可选依赖：没有安装时只跳过属性测试，不影响其他套件
    from hypothesis import HealthCheck, settings

    settings.register_profile(
        "qa",
        max_examples=30,
        deadline=None,
        # tmp_path 是文件系统夹具；每个 example 内部使用独立子目录，
        # 因此共享夹具不会造成状态串味（已在用例中显式隔离）。
        suppress_health_check=[HealthCheck.function_scoped_fixture],
    )
    settings.load_profile("qa")
except Exception:  # noqa: BLE001
    pass

QA_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = QA_ROOT.parent
for path in (str(REPO_ROOT / "src"), str(QA_ROOT)):
    if path not in sys.path:
        sys.path.insert(0, path)


@pytest.fixture(scope="session")
def env() -> dict:
    """已由 run-all.ps1 / harness.env up 启动的隔离环境。"""
    from harness.env import load_env

    label = __import__("os").environ.get("AW_QA_LABEL", "qa")
    try:
        return load_env(label)
    except SystemExit as exc:  # pragma: no cover - 环境缺失时明确失败
        pytest.exit(str(exc), returncode=2)


@pytest.fixture(scope="session")
def api(env):
    from harness.api import Api

    client = Api(env["base_url"], env["token"])
    yield client
    client.close()


@pytest.fixture(scope="session")
def fake(env):
    import httpx

    client = httpx.Client(base_url=env["fake_llm_control"], timeout=10)
    yield client
    client.close()


@pytest.fixture()
def scenario(fake):
    """把 Fake LLM 切到指定场景（一次性），测试结束复位。"""
    def _set(name: str, times: int = 1) -> None:
        response = fake.post("/__control/scenario", json={"name": name, "times": times})
        assert response.status_code == 200, response.text

    yield _set
    fake.post("/__control/scenario", json={"name": "normal", "times": 0})


@pytest.fixture()
def tmp_db(tmp_path):
    """真实迁移建库（每个测试独立 .db，绝不复用正式库）。"""
    from agent_workbench.storage.database import Database
    from agent_workbench.storage.migrations import apply_migrations

    db = Database(tmp_path / "qa.db")
    apply_migrations(db)
    yield db
    db.close_writer()


@pytest.fixture()
def repo(tmp_db):
    from agent_workbench.storage.repositories import Repository

    return Repository(tmp_db)


def dump(payload) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, default=str)
