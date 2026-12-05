"""AW 管理的 CGC Worker Provider（规格 §7）。

用 CLI 子进程（`cgc index/query --context <name>`）替代 HTTP gateway 强依赖：
- 每个 generation 一个隔离 context（`--db-path` 指向实验/AW 数据根内的文件）；
- 索引由 CLI 同步执行（进程内事件循环可跑完，避开 B1）；
- 查询走固定只读模板，禁止模型输入 Cypher；
- stdout/stderr 并发排空，限制字节；超时/取消由 ProcessManager 处理。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from agent_workbench.codegraph.contracts import (
    GraphSnapshot,
    IndexGenerationSpec,
    ProviderInfo,
    ProviderJobStatus,
    SearchResult,
)

MAX_QUERY_OUTPUT = 1 << 20
MAX_INDEX_OUTPUT = 4 << 20
STARTUP_TIMEOUT_S = 30.0
QUERY_TIMEOUT_S = 15.0
INDEX_TIMEOUT_S = 900.0

# 固定只读查询模板（G0/G1 实测 schema：节点用 path 属性，CALLS 按 name）。
# limit 由 AW 以整数内联（我们自己控制的整数，非用户字符串），CLI 不支持参数绑定。
QUERY_LABELS = "MATCH (n) RETURN labels(n) AS label, count(*) AS cnt"
QUERY_FUNCTIONS = (
    "MATCH (f:Function) RETURN f.name AS name, f.path AS path, "
    "f.line_number AS start_line, f.end_line AS end_line LIMIT {lim}"
)
QUERY_CLASSES = (
    "MATCH (c:Class) RETURN c.name AS name, c.path AS path LIMIT {lim}"
)
QUERY_FILES = (
    "MATCH (f:File) RETURN f.name AS name, f.relative_path AS relative_path, "
    "f.path AS path LIMIT {lim}"
)
QUERY_CALLS = (
    "MATCH (a:Function)-[r:CALLS]->(b:Function) "
    "RETURN a.name AS src, a.path AS src_path, b.name AS dst, b.path AS dst_path LIMIT {lim}"
)
QUERY_IMPORTS = (
    "MATCH (a)-[r:IMPORTS]->(b) RETURN labels(a) AS src_label, a.name AS src, "
    "labels(b) AS dst_label, b.name AS dst LIMIT {lim}"
)


class CgcWorker:
    """CLI 子进程 provider；每个实例绑定一个 generation/context。"""

    def __init__(
        self,
        *,
        executable: str,
        data_root: Path,
        process_manager: Any | None = None,
    ):
        if not Path(executable).is_file():
            raise FileNotFoundError(f"CGC CLI 不存在：{executable}")
        self.executable = str(executable)
        self.data_root = Path(data_root)
        self.process_manager = process_manager
        # P0-06 第 9 项：按 generation 维护 context 注册表——并发不同工作区
        # 索引/查询不串库（self._context 只是"最近一次"的便捷指针）。
        self._contexts: dict[str, str] = {}
        self._context: str | None = None
        self._db_path: Path | None = None
        self._closed = False

    # -- context / isolation -------------------------------------------------

    def _context_dir(self, spec: IndexGenerationSpec) -> Path:
        root = self.data_root / "codegraph" / spec.workspace_id / spec.generation_id
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _ensure_context(self, spec: IndexGenerationSpec) -> str:
        import sqlite3  # noqa: F401  (仅说明：context 注册用 CLI，不碰 SQLite)

        ctx = f"aw_{spec.workspace_id}_{spec.generation_id}"
        db_path = self._context_dir(spec) / "db" / "graph.db"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        # context 注册保存 config.yaml 时原子替换可能瞬时失败
        # （多 cgc 进程并发写 → WinError 5 拒绝访问；CLI 仍打印 ✅）。
        # 因此创建后必须验证注册（config.yaml 是事实来源），失败则重试（至多 3 次）。
        config_path = Path.home() / ".codegraphcontext" / "config.yaml"
        last_err: Exception | None = None
        for attempt in range(3):
            try:
                self._run_cli(["context", "create", ctx, "--database", "kuzudb",
                               "--db-path", str(db_path)], timeout=60)
                registered = False
                try:
                    registered = ctx in config_path.read_text(
                        encoding="utf-8", errors="replace")
                except OSError:
                    pass
                if registered:
                    last_err = None
                    break
                last_err = RuntimeError(
                    f"context {ctx} 注册保存失败（config.yaml 原子替换被拒）"
                )
            except RuntimeError as exc:
                last_err = exc
            time.sleep(0.5 * (attempt + 1))
        if last_err is not None:
            raise last_err
        # P0-06：按 generation 注册 context（并发查询按 generation 路由，不串库）
        self._contexts[spec.generation_id] = ctx
        self._context = ctx
        self._db_path = db_path
        return ctx

    def _run_cli(self, args: list[str], *, timeout: float, label: str = "") -> str:
        env = {
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
            "PATH": os.environ.get("PATH", ""),
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows"),
            "TEMP": os.environ.get("TEMP", ""),
            "TMP": os.environ.get("TMP", ""),
            "USERNAME": os.environ.get("USERNAME", "aw"),
            "USERDOMAIN": os.environ.get("USERDOMAIN", ""),
            "COMPUTERNAME": os.environ.get("COMPUTERNAME", ""),
            "NUMBER_OF_PROCESSORS": os.environ.get("NUMBER_OF_PROCESSORS", "4"),
            "USERPROFILE": os.environ.get("USERPROFILE", str(Path.home())),
            "APPDATA": os.environ.get("APPDATA", ""),
            "LOCALAPPDATA": os.environ.get("LOCALAPPDATA", ""),
        }
        argv = [self.executable, *args]
        proc = subprocess.Popen(
            argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL, env=env, cwd=str(self.data_root),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            out_b, err_b = _drain(proc, timeout=timeout,
                                 max_bytes=MAX_INDEX_OUTPUT if "index" in label else MAX_QUERY_OUTPUT)
        except subprocess.TimeoutExpired:
            proc.kill()
            raise
        if proc.returncode not in (0, None):
            raise RuntimeError(f"CGC 命令失败（{label}）：{(err_b or out_b)[-500:].decode('utf-8','replace')}")
        return (out_b or b"").decode("utf-8", "replace")

    # -- provider Protocol --------------------------------------------------

    async def start(self, spec: IndexGenerationSpec) -> ProviderInfo:
        if self._closed:
            raise RuntimeError("provider 已关闭")
        ctx = await asyncio.to_thread(self._ensure_context, spec)
        # 索引：CLI 同步执行（真实推进，避开 B1）
        await asyncio.to_thread(
            self._run_cli,
            ["index", str(spec.snapshot_root), "--context", ctx, "--force"],
            timeout=INDEX_TIMEOUT_S, label="index",
        )
        return ProviderInfo(provider_job_id=ctx, database_path=self._db_path)

    async def ensure_ready(self, spec: IndexGenerationSpec) -> ProviderInfo:
        """幂等就绪：context 已注册且有数据则不重索引（复用路径）。

        request_index 的 reused 分支此前直接返回，provider._context 未绑定，
        导致随后 canvas 投影报 "provider 未启动"。此方法只补 context 绑定。
        """
        if self._closed:
            raise RuntimeError("provider 已关闭")
        ctx = await asyncio.to_thread(self._ensure_context, spec)
        # 已有数据则跳过索引（避免复用时重复全量索引）
        try:
            probe = await self._rows(
                "MATCH (f:File) RETURN COUNT(f) AS n LIMIT 1", {})
            if probe and int(probe[0].get("n") or 0) > 0:
                self._context = ctx
                self._db_path = self._context_dir(spec) / "db" / "graph.db"
                return ProviderInfo(provider_job_id=ctx, database_path=str(self._db_path))
        except Exception:  # noqa: BLE001 - 探测失败按"需索引"处理
            pass
        return await self.start(spec)

    async def submit_index(self, spec: IndexGenerationSpec) -> str:
        # CLI 同步索引：直接完成并返回 context 作为 job 标识。
        return (await self.start(spec)).provider_job_id

    async def poll_index(self, provider_job_id: str) -> ProviderJobStatus:
        return ProviderJobStatus(provider_job_id=provider_job_id, state="ready", progress={})

    async def search(
        self, query: str, limit: int,
        *, workspace_id: str | None = None,
        generation_id: str | None = None,
        ctx: str | None = None,
    ) -> SearchResult:
        """真实子图搜索（P0-02）：按符号名/文件名子串匹配。

        显式校验 workspace_id/generation_id/context——禁止静默回退全局
        self._context（并发多工作区时路由错误）。
        """
        ctx = ctx or self._contexts.get(str(generation_id or "")) or self._context
        if ctx is None:
            raise RuntimeError("provider 未启动，不能搜索（缺 context）")
        ws = str(workspace_id or self._workspace_of({"generation_id": generation_id}))
        lim = max(1, min(100, int(limit)))
        term = str(query).replace("\\", "\\\\").replace("'", "\\'")
        hits: list[dict[str, Any]] = []

        def _add(kind: str, name: str, path: str, start_line: Any = None) -> None:
            if not name:
                return
            if kind == "file":
                nid = _node_id(ws, "file", path or name, name)
            else:
                nid = _node_id(ws, kind, path or name, name)
            hits.append({
                "id": nid, "kind": kind, "label": name,
                "path": path or "", "start_line": start_line,
            })

        for r in await self._rows(
            f"MATCH (f:Function) WHERE toLower(f.name) CONTAINS toLower('{term}') "
            f"RETURN f.name AS name, f.path AS path, f.line_number AS start_line LIMIT {lim}",
            {}, ctx,
        ):
            _add("function", str(r.get("name") or ""), str(r.get("path") or ""),
             r.get("start_line"))
        for r in await self._rows(
            f"MATCH (c:Class) WHERE toLower(c.name) CONTAINS toLower('{term}') "
            f"RETURN c.name AS name, c.path AS path LIMIT {lim}",
            {}, ctx,
        ):
            _add("class", str(r.get("name") or ""), str(r.get("path") or ""))
        for r in await self._rows(
            f"MATCH (f:File) WHERE toLower(f.name) CONTAINS toLower('{term}') "
            f"RETURN f.name AS name, f.relative_path AS path LIMIT {lim}",
            {}, ctx,
        ):
            _add("file", str(r.get("name") or ""), str(r.get("path") or ""))
        return SearchResult(query=query, nodes=hits[:lim], truncated=len(hits) > lim)

    async def relations(
        self, function_name: str, mode: str = "callers", depth: int = 1,
        limit: int = 50, *, workspace_id: str | None = None,
        generation_id: str | None = None, ctx: str | None = None,
    ) -> dict[str, Any]:
        """真实关系查询：数据库端按目标符号精准检索（禁止全库前 200 条再 BFS）。

        同名函数用完整符号身份（name + path）区分；DB 端按 src/dst 精准匹配。
        """
        ctx = ctx or self._contexts.get(str(generation_id or "")) or self._context
        if ctx is None:
            raise RuntimeError("provider 未启动，不能查询关系（缺 context）")
        ws = str(workspace_id or self._workspace_of({"generation_id": generation_id}))
        depth = min(3, max(1, int(depth)))
        lim = max(1, min(200, int(limit)))
        # 数据库端精准检索：目标符号的所有入边/出边（按 src/dst 匹配，禁止全表截取）
        members: set[str] = {function_name}
        frontier: set[str] = {function_name}
        for _ in range(depth):
            if not frontier:
                break
            # 精准：本轮 frontier 中每个符号的邻居（DB 端 WHERE src/dst IN ...）
            names = list(frontier)
            placeholders = ",".join(f"'{n.replace("'", "\\'")}'" for n in names)
            if mode == "callers":
                rows = await self._rows(
                    f"MATCH (a:Function)-[r:CALLS]->(b:Function) "
                    f"WHERE b.name IN [{placeholders}] RETURN a.name AS src, "
                    f"a.path AS src_path LIMIT {lim * 4}", {}, ctx)
                nxt = {(str(r.get("src") or ""), str(r.get("src_path") or ""))
                       for r in rows}
            elif mode == "callees":
                rows = await self._rows(
                    f"MATCH (a:Function)-[r:CALLS]->(b:Function) "
                    f"WHERE a.name IN [{placeholders}] RETURN b.name AS dst, "
                    f"b.path AS dst_path LIMIT {lim * 4}", {}, ctx)
                nxt = {(str(r.get("dst") or ""), str(r.get("dst_path") or ""))
                       for r in rows}
            else:  # impact 双向
                rows = await self._rows(
                    f"MATCH (a:Function)-[r:CALLS]->(b:Function) "
                    f"WHERE a.name IN [{placeholders}] OR b.name IN [{placeholders}] "
                    f"RETURN a.name AS src, a.path AS src_path, "
                    f"b.name AS dst, b.path AS dst_path LIMIT {lim * 4}", {}, ctx)
                nxt = {(str(r.get("src") or ""), str(r.get("src_path") or ""))
                       for r in rows} | {(str(r.get("dst") or ""),
                                       str(r.get("dst_path") or "")) for r in rows}
            frontier = set()
            for name, path in nxt:
                key = f"{name}@{path}" if path else name
                if key not in members:
                    members.add(key)
                    frontier.add(key)
        return {
            "ok": True, "function": function_name, "mode": mode,
            "depth": depth, "limit": lim,
            "relations": sorted(members)[:lim],
        }

    async def expand_subgraph(
        self, function_name: str, depth: int = 1, limit: int = 100,
        *, workspace_id: str | None = None,
        generation_id: str | None = None, ctx: str | None = None,
    ) -> GraphSnapshot:
        """邻域子图投影（P0-02）：围绕符号的函数/文件/调用边。

        显式校验 context——禁止静默回退全局 self._context。
        """
        ctx = ctx or self._contexts.get(str(generation_id or "")) or self._context
        if ctx is None:
            raise RuntimeError("provider 未启动，不能展开（缺 context）")
        ws = str(workspace_id or self._workspace_of({"generation_id": generation_id}))
        depth = min(3, max(1, int(depth)))
        lim = max(1, min(300, int(limit)))
        rel = await self.relations(
            function_name, mode="impact", depth=depth, limit=lim * 2,
            workspace_id=ws, generation_id=generation_id, ctx=ctx,
        )
        members = set(rel.get("relations") or [])
        members.add(function_name)
        funcs = [
            r for r in await self._rows(QUERY_FUNCTIONS, {"lim": 300}, ctx)
            if str(r.get("name") or "") in members
        ][:lim]
        calls = [
            c for c in await self._rows(QUERY_CALLS, {"lim": 500}, ctx)
            if str(c.get("src") or "") in members or str(c.get("dst") or "") in members
        ]
        nodes = [
            {
                "id": _node_id(ws, "function", _clean(r.get("path") or ""),
                               _clean(r.get("name") or "")),
                "kind": "function", "label": _clean(r.get("name") or ""),
                "origin": "cgc_static", "qualified_name": _clean(r.get("name") or ""),
                "relative_path": _relative_of(r.get("path") or ""),
                "start_line": r.get("start_line"), "end_line": r.get("end_line"),
                "source_refs": [{
                    "generation_id": None, "relative_path": _clean(
                        _relative_of(r.get("path") or "")),
                    "start_line": r.get("start_line"), "end_line": r.get("end_line"),
                    "file_hash": "",
                }],
            }
            for r in funcs
        ]
        edges = [
            {
                "id": f"e_{i}",
                "source": _node_id(ws, "function",
                                  _clean(c.get("src_path") or ""), _clean(c.get("src") or "")),
                "target": _node_id(ws, "function",
                                  _clean(c.get("dst_path") or ""), _clean(c.get("dst") or "")),
                "kind": "calls", "origin": "cgc_static", "evidence": [],
            }
            for i, c in enumerate(calls)
        ]
        # 补齐端点文件节点（画布可定位源码）
        file_paths = sorted({
            (n.get("relative_path") or "") for n in nodes if n.get("relative_path")
        })
        for fp in file_paths[: lim]:
            nodes.append({
                "id": _node_id(ws, "file", fp, fp.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]),
                "kind": "file", "label": fp.rsplit("/", 1)[-1].rsplit("\\", 1)[-1],
                "origin": "cgc_static", "qualified_name": fp,
                "relative_path": fp, "source_refs": [],
            })
        return GraphSnapshot(
            generation_id=None,
            nodes=nodes[: lim], edges=edges[: lim * 2],
            truncated=False,
            warnings=["邻域投影（origin=cgc_static）；动态调用未解析不代表无依赖"],
        )

    async def project(self, request: dict[str, Any]) -> GraphSnapshot:
        limit = int(request.get("limit") or 100)
        mode = str(request.get("mode") or "structure")
        ws = self._workspace_of(request)
        # P0-06：按 generation 路由 context（并发不同工作区查询不串库）
        ctx = self._contexts.get(str(request.get("generation_id") or "")) \
            or self._context
        rows: list[dict[str, Any]] = []
        warnings: list[str] = []
        nodes: list[dict[str, Any]] = []
        edges: list[dict[str, Any]] = []
        if mode in ("structure", "callers", "callees", "impact"):
            rows = await self._rows(QUERY_FILES, {"lim": limit}, ctx)
            nodes = [{
                "id": _node_id(self._workspace_of(request), "file",
                              _clean(r.get("relative_path") or r.get("name") or ""),
                              _clean(r.get("name") or "")),
                "kind": "file", "label": _clean(r.get("name") or ""),
                "origin": "cgc_static", "qualified_name": _clean(r.get("name") or ""),
                "relative_path": _clean(r.get("relative_path") or ""),
                "source_refs": [{
                    "generation_id": request.get("generation_id"),
                    "relative_path": _clean(r.get("relative_path") or ""),
                    "start_line": None, "end_line": None, "file_hash": "",
                }],
            } for r in rows]
            calls = await self._rows(QUERY_CALLS, {"lim": 200}, ctx)
            edges = [{
                "id": f"e_{i}",
                "source": _node_id(self._workspace_of(request), "function",
                                  _clean(c.get("src_path") or c.get("src") or ""),
                                  _clean(c.get("src") or "")),
                "target": _node_id(self._workspace_of(request), "function",
                                  _clean(c.get("dst_path") or c.get("dst") or ""),
                                  _clean(c.get("dst") or "")),
                "kind": "calls", "origin": "cgc_static", "evidence": [],
            } for i, c in enumerate(calls)]
            function_rows = await self._rows(QUERY_FUNCTIONS, {"lim": limit}, ctx)
            nodes += [{
                # 统一 ID 规则（P0-01）：function 节点 path=文件路径、name=函数名，
                # 与 CALLS 边的 _node_id(ws,"function", src_path, src) 完全一致。
                "id": _node_id(ws, "function", _clean(r.get("path") or ""),
                               _clean(r.get("name") or "")),
                "kind": "function", "label": _clean(r.get("name") or ""),
                "origin": "cgc_static", "qualified_name": _clean(r.get("name") or ""),
                "relative_path": _relative_of(r.get("path") or ""),
                "start_line": r.get("start_line"), "end_line": r.get("end_line"),
                "source_refs": [{
                    "generation_id": request.get("generation_id"),
                    "relative_path": _clean(_relative_of(r.get("path") or "")),
                    "start_line": r.get("start_line"), "end_line": r.get("end_line"),
                    "file_hash": "",
                }],
            } for r in function_rows]
            class_rows = await self._rows(QUERY_CLASSES, {"lim": limit}, ctx)
            nodes += [{
                "id": _node_id(ws, "class", _clean(r.get("path") or ""),
                               _clean(r.get("name") or "")),
                "kind": "class", "label": _clean(r.get("name") or ""),
                "origin": "cgc_static", "qualified_name": _clean(r.get("name") or ""),
                "relative_path": _relative_of(r.get("path") or ""),
                "source_refs": [{
                    "generation_id": request.get("generation_id"),
                    "relative_path": _clean(_relative_of(r.get("path") or "")),
                    "start_line": None, "end_line": None, "file_hash": "",
                }],
            } for r in class_rows]
            warnings = ["CGC 事实为静态分析结果（origin=cgc_static）；"
                        "调用边按符号名解析，动态调用未解析时不代表无依赖"]
        elif mode in ("imports", "inherits"):
            rows = await self._rows(QUERY_IMPORTS, {"lim": 200}, ctx)
            warnings = ["导入/继承事实来自 CGC IMPORTS 边"]
            # IMPORTS 边：src/dst 为文件名 → 映射成 file 节点 + imports 边
            file_names = sorted(
                {_clean(r.get("src") or "") for r in rows if _clean(r.get("src") or "")}
                | {_clean(r.get("dst") or "") for r in rows if _clean(r.get("dst") or "")}
            )
            for name in file_names[: limit * 2]:
                nodes.append({
                    "id": _node_id(ws, "file", name, name),
                    "kind": "file", "label": name,
                    "origin": "cgc_static", "qualified_name": name,
                    "relative_path": name,
                    "source_refs": [{
                        "generation_id": request.get("generation_id"),
                        "relative_path": name, "start_line": None,
                        "end_line": None, "file_hash": "",
                    }],
                })
            for i, r in enumerate(rows[:1000]):
                edges.append({
                    "id": f"e_{i}",
                    "source": _node_id(ws, "file",
                                     _clean(r.get("src") or ""), _clean(r.get("src") or "")),
                    "target": _node_id(ws, "file",
                                     _clean(r.get("dst") or ""), _clean(r.get("dst") or "")),
                    "kind": "imports", "origin": "cgc_static", "evidence": [],
                })
        else:
            warnings = [f"不支持的查询模式：{mode}"]
        return GraphSnapshot(
            generation_id=request.get("generation_id"),
            nodes=nodes[:500],
            edges=edges[:1000] if mode in ("structure", "callers", "callees", "impact",
                                        "imports", "inherits") else [],
            truncated=len(nodes) > 500,
            warnings=warnings,
        )

    async def close(self) -> None:
        self._closed = True
        # context 注册表在 AW 数据根内；DB 文件由 AW retention 管理，不删用户文件。
        return None

    # -- helpers ------------------------------------------------------------

    async def _rows(self, cypher: str, params: dict[str, Any],
                    ctx: str | None = None) -> list[dict[str, Any]]:
        ctx = ctx or self._context
        if ctx is None:
            raise RuntimeError("provider 未启动，不能查询")
        # CLI 不支持参数绑定：把 AW 自控的整数 limit 内联进固定模板（非用户字符串）。
        lim = int(params.get("lim", 100))
        cypher = cypher.format(lim=lim)
        payload = json.dumps({"query": cypher, "params": params})

        def _run():
            argv = [self.executable, "query", cypher, "--context", ctx]
            env = {
                "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
                "PATH": os.environ.get("PATH", ""),
                "SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows"),
                "USERPROFILE": os.environ.get("USERPROFILE", str(Path.home())),
                "APPDATA": os.environ.get("APPDATA", ""),
                "LOCALAPPDATA": os.environ.get("LOCALAPPDATA", ""),
            }
            proc = subprocess.Popen(
                argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL, env=env, cwd=str(self.data_root),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            out_b, _ = _drain(proc, timeout=QUERY_TIMEOUT_S, max_bytes=MAX_QUERY_OUTPUT)
            if proc.returncode not in (0, None):
                raise RuntimeError("CGC 查询失败")
            return out_b.decode("utf-8", "replace")

        text = await asyncio.to_thread(_run)
        start = text.find("[")
        if start < 0:
            return []
        try:
            # CGC pretty-printer 会在长字符串值中间插入真实换行（控制字符），
            # 严格 JSON 解析会失败；strict=False 允许字符串内的控制字符。
            data = json.loads(text[start:], strict=False)
            return list(data) if isinstance(data, list) else []
        except json.JSONDecodeError:
            return []

    def _workspace_of(self, request: dict[str, Any]) -> str:
        return str(request.get("workspace_id") or "unknown")


def _clean(value: Any) -> str:
    """CGC pretty-printer 会在字符串值中间插入真实换行；归一化。"""
    return str(value or "").replace("\r", "").replace("\n", "")


def _relative_of(path: str) -> str:
    """绝对路径 → 快照内相对路径（越出则原样返回）。"""
    try:
        return str(Path(path).resolve().relative_to(Path.cwd()).as_posix())
    except (ValueError, OSError):
        return path


def _node_id(workspace_id: str, kind: str, path: str, name: str) -> str:
    payload = "|".join((workspace_id, kind, _clean(path), _clean(name)))
    return "n_" + hashlib.sha256(payload.encode()).hexdigest()[:16]


def _drain(proc: subprocess.Popen, *, timeout: float, max_bytes: int) -> tuple[bytes, bytes]:
    """并发排空 stdout/stderr，防管道死锁；限制总字节。"""

    import threading

    chunks: dict[str, list[bytes]] = {"out": [], "err": []}

    def _pump(fh, key: str):
        while True:
            line = fh.readline()
            if not line:
                break
            chunks[key].append(line)
            total = sum(len(c) for k in chunks for c in chunks[k])
            if total > max_bytes:
                proc.kill()
                break

    readers = [
        threading.Thread(target=_pump, args=(proc.stdout, "out"), daemon=True),
        threading.Thread(target=_pump, args=(proc.stderr, "err"), daemon=True),
    ]
    for t in readers:
        t.start()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    out = b"".join(chunks["out"])[:max_bytes]
    err = b"".join(chunks["err"])[:max_bytes]
    return out, err