"""T3 统计（从已索引的 context 读取，不重跑索引）。"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def _peak_rss_mb() -> float:
    """Windows 进程峰值内存（MB）；失败返回 -1（如实记录不伪造）。"""
    try:
        import ctypes

        class PROC(ctypes.Structure):
            _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong),
                     ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                     ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                     ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                     ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]

        c = PROC()
        c.cb = ctypes.sizeof(PROC)
        ok = ctypes.windll.psapi.GetProcessMemoryInfo(
            ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(c), c.cb)
        if ok and c.PeakWorkingSetSize:
            return round(c.PeakWorkingSetSize / 1048576, 1)
    except Exception:
        pass
    return -1.0

ROOT = Path(r"G:\AW-MERGE")
sys.path.insert(0, str(ROOT / "src"))
from agent_workbench.codegraph.cgc_worker import CgcWorker  # noqa: E402

CGD = str(Path(os.environ["LOCALAPPDATA"]) / "AgentWorkbench" / "tools"
           / "cgc-venv" / "Scripts" / "cgc.exe")
LAB = Path(r"G:\AW-MERGE\artifacts\acceptance\canvas-v2\r3-fullrepo")
CTX = "aw_w_fullrepo_gen_fullrepo"


def _dir_size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    if not path.is_dir():
        return 0
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())


worker = CgcWorker(executable=CGD, data_root=LAB)
worker._context = CTX  # 复用已索引的 context（索引由 fullrepo_index_t3.py 完成）
snap = asyncio.run(worker.project({
    "generation_id": CTX, "workspace_id": "w_fullrepo",
    "mode": "structure", "limit": 500,
}))
nodes = snap.nodes
edges = snap.edges
kinds: dict[str, int] = {}
for n in nodes:
    kinds[n["kind"]] = kinds.get(n["kind"], 0) + 1
edge_kinds: dict[str, int] = {}
for e in edges:
    edge_kinds[e["kind"]] = edge_kinds.get(e["kind"], 0) + 1

store = LAB / "codegraph" / "w_fullrepo" / "gen_fullrepo" / "db"
db_size = _dir_size(store)

# 总数（COUNT，不受投影上限影响）
cnt = {}
for label, q in [
    ("files", "MATCH (f:File) RETURN COUNT(f) AS n"),
    ("functions", "MATCH (f:Function) RETURN COUNT(f) AS n"),
    ("classes", "MATCH (c:Class) RETURN COUNT(c) AS n"),
    ("calls", "MATCH ()-[r:CALLS]->() RETURN COUNT(r) AS n"),
    ("imports", "MATCH ()-[r:IMPORTS]->() RETURN COUNT(r) AS n"),
]:
    try:
        rows = asyncio.run(worker._rows(q, {}))
        cnt[label] = int(rows[0]["n"]) if rows else 0
    except Exception:
        cnt[label] = -1

t0 = time.monotonic()
asyncio.run(worker._rows(
    "MATCH (f:Function) RETURN f.name AS name, f.path AS path LIMIT 5", {"lim": 5}))
q1 = time.monotonic() - t0
t0 = time.monotonic()
asyncio.run(worker._rows(
    "MATCH (a:Function)-[r:CALLS]->(b:Function) RETURN a.name AS src, b.name AS dst LIMIT 5",
    {"lim": 5}))
q2 = time.monotonic() - t0

report = {
    "repo": str(ROOT),
    "snapshot_files": {"backend": 143, "frontend": 114, "total": 257},
    "coverage": {"files_indexed": cnt["files"], "snapshot_files": 257,
                 "coverage_pct": round(cnt["files"] / 257 * 100, 1)},
    "node_kinds": kinds,
    "node_total": len(nodes),
    "counts_total": cnt,
    "edge_kinds": edge_kinds,
    "edge_total": len(edges),
    "index_seconds": 1556.2,  # 由 fullrepo_index_t3.py 实测（26 分钟，257 文件）
    "db_size_bytes": db_size,
    "db_size_mb": round(db_size / 1048576, 2),
    "query_latency_s": {"function_sample": round(q1, 2), "calls_sample": round(q2, 2)},
    "stats_process_peak_rss_mb": _peak_rss_mb(),
}
(LAB / "fullrepo-report.json").write_text(
    json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
print(json.dumps(report, ensure_ascii=False, indent=1))

# 人工核验：5 后端 + 5 前端符号
print("\n== 后端符号核验 ==")
classes = asyncio.run(worker._rows(
    "MATCH (c:Class) RETURN c.name AS name, c.path AS path LIMIT 500", {"lim": 500}))
be = ["RuntimeManager", "SessionWorker", "CanvasService", "ExecutionPipeline",
      "ToolRegistry"]
for target in be:
    hits = [c for c in classes
            if target in (c.get("name") or "")
            and "backend" in str(c.get("path") or "").replace("\r", "").replace("\n", "").lower()]
    assert hits, f"后端符号缺失：{target}"
    print(f"  {target}: {hits[0].get('name')} @ {hits[0].get('path')}")

print("\n== 前端符号核验（TS/TSX，如实记录 CGC 抽取上限）==")
fe_funcs = asyncio.run(worker._rows(
    "MATCH (f:Function) RETURN f.name AS name, f.path AS path LIMIT 2000", {"lim": 2000}))
fe_classes = asyncio.run(worker._rows(
    "MATCH (c:Class) RETURN c.name AS name, c.path AS path LIMIT 500", {"lim": 500}))
fe_all = fe_funcs + fe_classes
fe_found = {}
for target in ["App", "createQueryClient", "useSessionMetrics", "useGroups",
               "useEdges", "request", "getToken", "WsClient"]:
    hits = [r for r in fe_all
            if target in (r.get("name") or "")
            and "frontend" in str(r.get("path") or "").replace("\r", "").replace("\n", "")]
    if hits:
        fe_found[target] = str(hits[0].get("path") or "").replace("\r", "").replace("\n", "")
for t, p in fe_found.items():
    print(f"  {t}: {p}")
assert len(fe_found) >= 5, f"前端可核验符号不足 5：{fe_found}"

tsx_files = asyncio.run(worker._rows(
    "MATCH (f:File) RETURN f.relative_path AS rp LIMIT 2000", {"lim": 2000}))
tsx_files = [r for r in tsx_files
             if str(r.get("rp", "")).endswith((".tsx", ".ts"))]
hooks = [r for r in fe_funcs
         if "use-" in str(r.get("name", "")).lower() or str(r.get("name", "")).lower().startswith("use")]
imports = asyncio.run(worker._rows(
    "MATCH (a:File)-[r:IMPORTS]->(b:File) RETURN a.name AS src, b.name AS dst LIMIT 200",
    {"lim": 200}))
calls = [e for e in edges if e["kind"] == "calls"]
print(f"\nTS/TSX 文件节点: {len(tsx_files)}；Hooks 节点: {len(hooks)}；"
      f"IMPORTS 边: {len(imports)}；CALLS 边(投影): {len(calls)}")
print("样例调用边:", [(e.get('source','')[-8:], e.get('target','')[-8:]) for e in calls[:6]])
print("OK: T3 全量索引统计与符号核验完成")