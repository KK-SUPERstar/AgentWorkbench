"""Hypothesis：代码图谱（codegraph）不变量。

codegraph 不是孤立模块：它被 canvas service（索引作业/原子发布）、代码画布 REST、
Agent 工具（codegraph_* / canvas_*）和前端画布共同使用。这里锁定三件事：

1. 快照只包含允许的源码，秘密/数据库/依赖/软链一律排除（数据泄漏面）；
2. manifest 哈希只由内容决定，与顺序、mtime 无关（可复现、可审计）；
3. 索引完整性必须 fail-closed（空项目 EMPTY，非空项目无事实即拒发）。
"""

from __future__ import annotations

import ast
from pathlib import Path
from uuid import uuid4

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from agent_workbench.codegraph.integrity import IntegrityError, verify_readback
from agent_workbench.codegraph.isolation import (
    IsolationViolation,
    generation_store_root,
    verify_db_binding,
    workspace_store_root,
)
from agent_workbench.codegraph.snapshot import (
    EXCLUDE_DIRS,
    SOURCE_EXTENSIONS,
    build_manifest,
    create_snapshot,
)

REPO = Path(__file__).resolve().parents[2]


def _write_tree(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


@given(files=st.dictionaries(
    st.sampled_from(["a.py", "pkg/b.ts", "pkg/deep/c.go", "docs/x.md", "conf/app.yaml"]),
    st.text(min_size=0, max_size=200), min_size=0, max_size=5))
@settings(max_examples=25, deadline=None)
def test_manifest_is_deterministic_and_content_addressed(tmp_path, files) -> None:
    root = tmp_path / uuid4().hex
    _write_tree(root, files)
    first = build_manifest(root)
    second = build_manifest(root)
    assert first["manifest_hash"] == second["manifest_hash"]
    assert first["file_count"] == len(files)
    assert [e["relative_path"] for e in first["entries"]] == sorted(e["relative_path"] for e in first["entries"])
    # 只靠改 mtime 不应改变哈希
    for entry in first["entries"]:
        (root / entry["relative_path"]).touch()
    assert build_manifest(root)["manifest_hash"] == first["manifest_hash"]


@given(secret_name=st.sampled_from(["id_rsa", "server.pem", "prod.key", "prod.db", "app.log", "x.env"]))
def test_manifest_excludes_secrets_and_databases(tmp_path, secret_name) -> None:
    root = tmp_path / uuid4().hex
    _write_tree(root, {"app.py": "print(1)\n", "docs/a.md": "# a\n", secret_name: "SECRET"})
    manifest = build_manifest(root)
    paths = {e["relative_path"] for e in manifest["entries"]}
    assert "app.py" in paths
    assert secret_name not in paths, f"快照泄漏了敏感/非源码文件：{secret_name}"


@given(excluded=st.sampled_from(sorted(EXCLUDE_DIRS)))
def test_manifest_excludes_dependency_and_vcs_dirs(tmp_path, excluded) -> None:
    root = tmp_path / uuid4().hex
    _write_tree(root, {"app.py": "x=1\n", f"{excluded}/lib.py": "LEAK=1\n"})
    paths = {e["relative_path"] for e in build_manifest(root)["entries"]}
    assert f"{excluded}/lib.py" not in paths
    assert all(not p.startswith(f"{excluded}/") for p in paths)


@given(ext=st.sampled_from(sorted(SOURCE_EXTENSIONS)))
def test_supported_extension_is_indexed(tmp_path, ext) -> None:
    root = tmp_path / uuid4().hex
    _write_tree(root, {f"mod{ext}": "content\n"})
    assert f"mod{ext}" in {e["relative_path"] for e in build_manifest(root)["entries"]}


def test_snapshot_rejects_symlinked_root(tmp_path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (real / "a.py").write_text("x=1\n", encoding="utf-8")
    link = tmp_path / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("当前文件系统不允许创建目录软链")
    with pytest.raises(ValueError):
        create_snapshot(link, tmp_path / "dest")


# ------------------------------------------------------------ 物理隔离
def test_isolation_rejects_global_cgc_directory(tmp_path) -> None:
    allowed = tmp_path / "lab"
    allowed.mkdir()
    bad = allowed / "codegraphcontext" / "graph.db"
    bad.parent.mkdir(parents=True)
    with pytest.raises(IsolationViolation):
        verify_db_binding(object(), expected_db_path=bad, allowed_root=allowed,
                          context_name="aw_ws_1")


def test_isolation_rejects_out_of_root_and_bad_context(tmp_path) -> None:
    allowed = tmp_path / "lab"
    allowed.mkdir()
    with pytest.raises(IsolationViolation):
        verify_db_binding(object(), expected_db_path=tmp_path / "elsewhere.db",
                          allowed_root=allowed, context_name="aw_ws_1")
    inside = allowed / "graph.db"
    with pytest.raises(IsolationViolation):
        verify_db_binding(object(), expected_db_path=inside, allowed_root=allowed,
                          context_name="global-default")
    with pytest.raises(IsolationViolation):
        verify_db_binding(object(), expected_db_path=inside, allowed_root=allowed,
                          context_name=None)


def test_isolation_accepts_aw_context_inside_root(tmp_path) -> None:
    allowed = tmp_path / "lab"
    allowed.mkdir()
    inside = allowed / "graph.db"
    report = verify_db_binding(object(), expected_db_path=inside, allowed_root=allowed,
                               context_name="aw_ws_1")
    assert report["isolation"] == "verified"


def test_store_roots_are_per_workspace_and_per_generation(tmp_path) -> None:
    a = workspace_store_root(tmp_path, "ws_a")
    b = workspace_store_root(tmp_path, "ws_b")
    assert a != b
    assert generation_store_root(tmp_path, "ws_a", "gen1") != generation_store_root(tmp_path, "ws_a", "gen2")


@pytest.mark.xfail(
    strict=True,
    reason="D-03 已知架构缺陷：codegraph.isolation.verify_db_binding 在生产代码中无调用点，"
           "索引主路径（canvas service）未执行物理 DB 隔离校验。修复后 XPASS 强制移除标记。",
)
def test_isolation_verification_is_wired_into_production_path() -> None:
    """隔离校验必须被真实调用，否则"已验证隔离"只是声明。"""
    callers: list[str] = []
    for path in (REPO / "src" / "agent_workbench").rglob("*.py"):
        if path.name == "isolation.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = ""
                if isinstance(node.func, ast.Name):
                    name = node.func.id
                elif isinstance(node.func, ast.Attribute):
                    name = node.func.attr
                if name == "verify_db_binding":
                    callers.append(f"{path.relative_to(REPO)}:{node.lineno}")
    assert callers, "verify_db_binding 没有任何生产调用点：隔离校验未接入"


# ------------------------------------------------------------ 索引完整性
def _manifest(tmp_path: Path, files: dict[str, str]) -> tuple[dict, Path]:
    root = tmp_path / "ws"
    _write_tree(root, files)
    return build_manifest(root), root


def test_empty_workspace_is_explicitly_empty_not_verified(tmp_path) -> None:
    manifest, root = _manifest(tmp_path, {})
    report = verify_readback(manifest=manifest, snapshot_root=root,
                             facts={}, expected_symbols=[], expected_calls=[])
    assert report["verdict"] == "empty"
    assert report["warnings"]


def test_nonempty_workspace_without_facts_is_rejected(tmp_path) -> None:
    manifest, root = _manifest(tmp_path, {"a.py": "def f():\n    return 1\n"})
    with pytest.raises(IntegrityError):
        verify_readback(manifest=manifest, snapshot_root=root, facts={},
                        expected_symbols=[], expected_calls=[])


def test_missing_known_symbol_is_rejected(tmp_path) -> None:
    manifest, root = _manifest(tmp_path, {"a.py": "def f():\n    return 1\n"})
    facts = {"files": [{"relative_path": "a.py"}],
             "functions": [{"name": "g", "path": str(root / "a.py")}],
             "classes": [], "calls": []}
    with pytest.raises(IntegrityError):
        verify_readback(manifest=manifest, snapshot_root=root, facts=facts,
                        expected_symbols=["f"], expected_calls=[])


def test_source_path_outside_snapshot_is_rejected(tmp_path) -> None:
    manifest, root = _manifest(tmp_path, {"a.py": "def f():\n    return 1\n"})
    facts = {"files": [{"relative_path": "a.py"}],
             "functions": [{"name": "f", "path": str(tmp_path / "outside.py")}],
             "classes": [], "calls": []}
    with pytest.raises(IntegrityError):
        verify_readback(manifest=manifest, snapshot_root=root, facts=facts,
                        expected_symbols=["f"], expected_calls=[])


def test_verified_when_facts_match_manifest(tmp_path) -> None:
    manifest, root = _manifest(tmp_path, {"a.py": "def f():\n    return 1\n"})
    facts = {"files": [{"relative_path": "a.py"}],
             "functions": [{"name": "f", "path": str(root / "a.py")},
                           {"name": "g", "path": str(root / "a.py")}],
             "classes": [], "calls": [{"src": "f", "dst": "g"}]}
    report = verify_readback(manifest=manifest, snapshot_root=root, facts=facts,
                             expected_symbols=["f"], expected_calls=[("f", "g")])
    assert report["verdict"] == "verified"
    assert report["eligible_files"] == 1

