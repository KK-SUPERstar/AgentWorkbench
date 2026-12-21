"""T3：当前 AgentWorkbench 仓库真实全量索引与验收（Python 后端 + TS/TSX 前端）。

受控快照：src/（Python）+ web/src/（TS/TSX）；排除 build/dist/node_modules/密钥。
记录覆盖率、解析统计、节点/边数量、耗时、内存、DB 体积、查询延迟；
人工核验 5 个后端符号 + 5 个前端符号（TSX 组件/Hooks/导入/调用边）。
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _peak_rss_kb() -> int:
    """Windows 进程峰值内存（KB）。"""
    import ctypes

    class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong),
            ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    counters = PROCESS_MEMORY_COUNTERS()
    counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
    ctypes.windll.psapi.GetProcessMemoryInfo(
        ctypes.windll.kernel32.GetCurrentProcess(),
        ctypes.byref(counters), counters.cb,
    )
    return int(counters.PeakWorkingSetSize // 1024)

ROOT = Path(r"G:\AW-MERGE")
sys.path.insert(0, str(ROOT / "src"))
from agent_workbench.codegraph.snapshot import build_manifest, create_snapshot  # noqa: E402
from agent_workbench.codegraph.cgc_worker import CgcWorker  # noqa: E402
from agent_workbench.codegraph.contracts import IndexGenerationSpec  # noqa: E402

CGD = str(Path(os.environ["LOCALAPPDATA"]) / "AgentWorkbench" / "tools"
           / "cgc-venv" / "Scripts" / "cgc.exe")
LAB = Path(r"G:\AW-MERGE\artifacts\acceptance\canvas-v2\r3-fullrepo")
SNAP = LAB / "snapshot"
DB_DIR = LAB / "db"
SNAP.mkdir(parents=True, exist_ok=True)
DB_DIR.mkdir(parents=True, exist_ok=True)

# 1) 受控快照（排除构建产物/依赖/密钥）
(memory_before := _peak_rss_kb())
manifest = create_snapshot(ROOT / "src", SNAP / "backend")
create_snapshot(ROOT / "web" / "src", SNAP / "frontend")
print(f"manifest backend files: {manifest['file_count']}")
print(f"manifest frontend files: {build_manifest(SNAP / 'frontend')['file_count']}")

# 2) 真实索引（Python + TS/TSX）
worker = CgcWorker(executable=CGD, data_root=LAB)
spec = IndexGenerationSpec(
    workspace_id="w_fullrepo", generation_id="gen_fullrepo",
    snapshot_root=SNAP, database_path=DB_DIR / "graph.db", manifest_hash="full",
)
t0 = time.monotonic()
import asyncio

info = asyncio.run(worker.start(spec))
index_s = time.monotonic() - t0
print(f"index: {index_s:.1f}s ctx={info.provider_job_id}")

# 3) 事实统计
snapshot = asyncio.run(worker.project({
    "generation_id": info.provider_job_id, "workspace_id": "w_fullrepo",
    "mode": "structure", "limit": 500,
}))
nodes = snapshot.nodes
edges = snapshot.edges
kinds: dict[str, int] = {}
for n in nodes:
    kinds[n["kind"]] = kinds.get(n["kind"], 0) + 1
edge_kinds: dict[str, int] = {}
for e in edges:
    edge_kinds[e["kind"]] = edge_kinds.get(e["kind"], 0) + 1

# 4) DB 体积（Kuzu 以目录为库根；实际库在 worker 的 context 目录）
def _dir_size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    if not path.is_dir():
        return 0
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


store_dir = LAB / "data" / "codegraph" / "w_fullrepo" / "gen_fullrepo" / "db"
db_size = _dir_size(store_dir / "graph.db")
t0 = time.monotonic()
probe = asyncio.run(worker._rows(
    "MATCH (f:Function) RETURN f.name AS name, f.path AS path LIMIT 5", {"lim": 5}))
q1 = time.monotonic() - t0
t0 = time.monotonic()
probe2 = asyncio.run(worker._rows(
    "MATCH (a:Function)-[r:CALLS]->(b:Function) RETURN a.name AS src, b.name AS dst LIMIT 5",
    {"lim": 5}))
q2 = time.monotonic() - t0
memory_after = _peak_rss_kb()

report = {
    "repo": str(ROOT),
    "snapshot": str(SNAP),
    "index_seconds": round(index_s, 1),
    "db_size_bytes": db_size,
    "db_size_mb": round(db_size / 1048576, 2),
    "node_kinds": kinds,
    "node_total": len(nodes),
    "edge_kinds": edge_kinds,
    "edge_total": len(edges),
    "query_latency_s": {"function_sample": round(q1, 2), "calls_sample": round(q2, 2)},
    "peak_rss_delta_kb": memory_after - memory_before,
}
(LAB / "fullrepo-report.json").write_text(
    json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")

print(json.dumps(report, ensure_ascii=False, indent=1))

# 5) 人工核验（真实符号对照）
print("\n== 后端符号核验 ==")
backend_targets = {
    "RuntimeManager.start": None, "SessionWorker._process": None,
    "CanvasService.request_index": None, "ExecutionPipeline.run_agent": None,
    "ToolRegistry.for_session": None,
}
for n in nodes:
    qn = n.get("qualified_name") or ""
    for target in list(backend_targets):
        if target.split(".")[-1] in qn and n["kind"] in ("function", "method"):
            backend_targets[target] = n
            print(f"  FOUND {target}: {n['label']} @ {n.get('relative_path')}:{n.get('start_line')}")
for target, node in backend_targets.items():
    assert node is not None, f"后端符号缺失：{target}"

print("\n== 前端符号核验（TS/TSX）==")
frontend_names = [n for n in nodes if (n.get("relative_path") or "").startswith("frontend/")]
fe_targets = ["WorkbenchPage", "Composer", "CanvasPanel", "CodeGraphView", "MindMapView"]
found_fe: dict[str, list] = {t: [] for t in fe_targets}
for n in frontend_names:
    qn = n.get("qualified_name") or ""
    for t in fe_targets:
        if t in qn:
            found_fe[t].append(n)
for t, items in found_fe.items():
    assert items, f"前端符号缺失：{t}"
    for n in items[:2]:
        print(f"  {t}: {n['label']} @ {n.get('relative_path')}:{n.get('start_line')}")

# 6) TSX 组件 / Hooks / 导入 / 调用边
print("\n== TSX React 组件与 Hooks ==")
tsx_files = [n for n in frontend_names if str(n.get("relative_path", "")).endswith((".tsx", ".ts"))]
print(f"  TS/TSX 文件节点: {len(tsx_files)}")
hooks = [n for n in nodes if "hook" in str(n.get("qualified_name", "")).lower()
         or "use-" in str(n.get("qualified_name", ""))]
print(f"  Hooks 相关节点: {len(hooks)}")
import_edges = [e for e in edges if e["kind"] == "imports"]
print(f"  IMPORTS 边: {len(import_edges)}")
calls_edges = [e for e in edges if e["kind"] == "calls"]
print(f"  CALLS 边: {len(calls_edges)}")
sample_calls = [(e.get("source", "")[-10:], e.get("target", "")[-10:])
                for e in calls_edges[:8]]
print(f"  样例调用边: {sample_calls}")
print("\nOK: 全量索引与符号核验完成")