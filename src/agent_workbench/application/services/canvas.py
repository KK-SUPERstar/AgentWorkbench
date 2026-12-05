"""画布应用服务（规格 §6/§8）：文档 CRUD、CAS、授权、幂等、引用校验。

状态机：文档 loading→ready→stale/failed；generation building→ready→stale/superseded。
provider 注入（Protocol），真实 CGC 集成受 G0 阻塞；AW 侧逻辑全部可单测。
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Protocol

from agent_workbench.codegraph.contracts import (
    CodeGraphProvider,
    GraphSnapshot,
    IndexGenerationSpec,
    ProviderUnavailable,
)
from agent_workbench.codegraph.normalize import normalize
from agent_workbench.storage.canvas_repository import CanvasRepository

MAX_NODES_PER_SNAPSHOT = 100
MAX_EDGES_PER_SNAPSHOT = 200
MAX_OPS_PER_PATCH = 50
MAX_CANVAS_NODES = 500
MAX_CANVAS_EDGES = 1000
SOURCE_PREVIEW_LIMIT = 200
SOURCE_PREVIEW_BYTES = 32 * 1024


class ConversationResolver(Protocol):
    """把 session_id 解析成 (conversation_id, workspace_root, permissions)。"""

    def resolve(self, session_id: str) -> dict[str, Any]: ...


class CanvasService:
    def __init__(
        self,
        repo: CanvasRepository,
        provider: CodeGraphProvider | None,
        resolver: ConversationResolver,
        *,
        data_root: Path,
        event_bus: Any | None = None,
    ):
        self.repo = repo
        self.provider = provider
        self.resolver = resolver
        self.data_root = Path(data_root)
        # 无注入时惰性建 EventBus（生产由 AppService 传真实 bus；单测可传 stub）。
        if event_bus is None:
            from agent_workbench.runtime.events import EventBus

            event_bus = EventBus()
        self.event_bus = event_bus

    # ---- helpers -----------------------------------------------------------

    @staticmethod
    def _hash_request(payload: dict[str, Any]) -> str:
        body = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(body.encode()).hexdigest()

    def _workspace(self, workspace_id: str) -> dict[str, Any] | None:
        return self.repo.get_workspace(workspace_id)

    def _require(self, session_id: str) -> dict[str, Any]:
        info = self.resolver.resolve(session_id)
        if not info or not info.get("conversation_id"):
            raise KeyError("会话不存在或已归档")
        if not info.get("workspace_root"):
            raise ValueError("会话没有工作区，不允许图谱/画布操作")
        if not info.get("permissions", {}).get("read"):
            raise PermissionError("会话缺少 read 权限，不能访问画布")
        ws_id = str(info.get("workspace_id") or "")
        if ws_id:
            # 文档/代次表都有 workspace 外键；先确保工作区行存在（幂等）。
            self.repo.upsert_workspace(ws_id, str(info["workspace_root"]))
        return info

    def _require_canvas_edit(self, session_id: str) -> None:
        info = self._require(session_id)
        if not info.get("permissions", {}).get("canvas_edit"):
            raise PermissionError("会话缺少 canvas_edit 权限，不能编辑业务画布")

    # ---- index -------------------------------------------------------------

    def index_status(self, session_id: str) -> dict[str, Any]:
        info = self._require(session_id)
        ws_id = str(info.get("workspace_id") or "")
        ws = self.repo.get_workspace(ws_id) if ws_id else None
        active = self.repo.active_generation(ws_id) if ws else None
        return {
            "workspace_id": ws_id,
            "active_generation_id": (active or {}).get("id"),
            "state": (active or {}).get("state"),
            "provider_ready": self.provider is not None,
        }

    async def request_index(self, session_id: str, *, force: bool = False) -> dict[str, Any]:
        """P0-03 异步索引：受理即返回（queued），执行由独立后台 Worker 完成。

        - canvas_index 工具秒级返回 job_id，不占用 Agent 轮次；
        - 索引在 _run_index_job 后台任务中执行（真实 CGC CLI 子进程）；
        - 完成后原子发布 + 自动投影 loading 文档 + canvas.updated 事件。
        """
        info = self._require(session_id)
        from agent_workbench.codegraph.contracts import IndexGenerationSpec

        ws_id = str(info.get("workspace_id") or "")
        active = self.repo.active_generation(ws_id)
        if active and active["state"] == "ready" and not force:
            # 复用：仍需绑定 provider context（幂等，不重索引）
            root = Path(str(info["workspace_root"])).resolve()
            spec = IndexGenerationSpec(
                workspace_id=ws_id, generation_id=active["id"],
                snapshot_root=str(root),
                database_path=self._store_dir(ws_id, "db") / active["id"] / "graph.db",
                manifest_hash=active.get("manifest_hash") or "",
            )
            ensure = getattr(self.provider, "ensure_ready", None)
            if ensure is not None:
                await ensure(spec)
            return {"reused": True, "generation_id": active["id"], "state": "ready"}
        if self.provider is None:
            raise ProviderUnavailable("CGC 未安装或未配置（503 CGC_UNAVAILABLE）")
        root = Path(str(info["workspace_root"])).resolve()
        repo = self.repo
        repo.upsert_workspace(ws_id, str(root))
        manifest_hash = self._manifest_hash(root)
        generation_id = repo.create_generation(
            ws_id, manifest_hash, "cgc-0.6.13", "falkordb",
            str(self._store_dir(ws_id, "db")),
        )
        job_id = repo.create_job(ws_id, generation_id, str(info["conversation_id"]))
        repo.update_job(job_id, "queued")
        # 后台执行（不 await）：不阻塞 Agent 轮次
        self._spawn_index_job(job_id, ws_id, generation_id, root, manifest_hash)
        return {"job_id": job_id, "generation_id": generation_id, "state": "queued"}
    def _spawn_index_job(self, job_id: str, ws_id: str, generation_id: str,
                         root: Path, manifest_hash: str) -> None:
        """启动独立后台索引 Worker（asyncio 任务；进程退出即取消）。"""
        import asyncio

        if getattr(self, "_index_tasks", None) is None:
            self._index_tasks = {}
        self._index_tasks[job_id] = asyncio.create_task(
            self._run_index_job(job_id, ws_id, generation_id, root, manifest_hash),
            name=f"index-job-{job_id}",
        )

    async def _run_index_job(self, job_id: str, ws_id: str, generation_id: str,
                             root: Path, manifest_hash: str) -> None:
        """独立 Worker：真实索引 → validating → 原子发布 → 自动投影。"""
        repo = self.repo
        repo.update_job(job_id, "snapshotting")
        repo.update_job(job_id, "indexing")
        try:
            from agent_workbench.codegraph.contracts import IndexGenerationSpec

            spec = IndexGenerationSpec(
                workspace_id=ws_id, generation_id=generation_id,
                snapshot_root=root, database_path=self._store_dir(ws_id, "db"),
                manifest_hash=manifest_hash,
            )
            await self.provider.start(spec)
        except Exception as exc:  # noqa: BLE001
            repo.update_job(job_id, "failed", error=str(exc))
            repo.finish_generation(generation_id, "failed")
            self.event_bus.emit(
                "codegraph.index.finished", None,
                workspace_id=ws_id, job_id=job_id, status="failed",
            )
            return
        # validating：真实事实读回 + AW 完整性校验（不发布无事实代）
        try:
            snapshot = await self.provider.project({
                "generation_id": generation_id, "workspace_id": ws_id,
                "mode": "structure", "limit": 100,
            })
            from agent_workbench.codegraph.integrity import verify_readback

            facts = {
                "files": [n for n in snapshot.nodes if n.get("kind") == "file"],
                "functions": [n for n in snapshot.nodes if n.get("kind") == "function"],
                "classes": [n for n in snapshot.nodes if n.get("kind") == "class"],
                "calls": [{"src": e.get("source", "")[-12:], "dst": e.get("target", "")[-12:]}
                         for e in snapshot.edges if e.get("kind") == "calls"],
            }
            manifest = self._manifest(root)
            evidence = verify_readback(
                manifest=manifest, snapshot_root=root, facts=facts,
                expected_symbols=[], expected_calls=[],
            )
        except Exception as exc:  # noqa: BLE001 - INDEX_INCOMPLETE
            repo.update_job(job_id, "failed", error=f"INDEX_INCOMPLETE: {exc}")
            repo.finish_generation(generation_id, "failed")
            self.event_bus.emit(
                "codegraph.index.finished", None,
                workspace_id=ws_id, job_id=job_id, status="failed",
            )
            # 缺陷 7 修复：索引失败 → 绑定该 job 的 loading 文档同步 failed（禁止无限 loading）
            self._fail_pending_docs(job_id)
            return
        repo.update_job(job_id, "validating",
                        progress={"indexed_files": evidence.get("indexed_files")})
        # 原子发布：job=ready、generation=ready、active=new 同一事务
        #（空工作区 verdict=empty 也是合法 ready 状态）
        if not repo.publish_generation(ws_id, generation_id, job_id):
            repo.update_job(job_id, "failed", error="atomic publish lost")
            return
        repo.update_job(job_id, "ready",
                        progress={"verdict": evidence.get("verdict", "verified")})
        self.event_bus.emit(
            "codegraph.index.finished", None,
            workspace_id=ws_id, job_id=job_id, status="ready",
            generation_id=generation_id,
        )
        # V1 §2.3：索引完成后自动投影 loading 文档（不产生新 AI turn）。
        await self._materialize_pending(job_id, ws_id, generation_id)

    def _fail_pending_docs(self, job_id: str) -> None:
        """缺陷 7：索引失败/取消 → 绑定该 job 的 loading 文档同步 failed。"""
        for row in self.repo.pending_documents_for_job(job_id):
            doc = self.repo.get_document(row["id"])
            if doc and doc.get("status") == "loading":
                self.repo.update_document(row["id"], status="failed")
                self.event_bus.emit(
                    "canvas.updated", doc.get("conversation_id"),
                    canvas_id=row["id"], status="failed",
                )

    async def _materialize_pending(self, job_id: str, ws_id: str,
                                 generation_id: str) -> int:
        """投影绑定该 job 的 loading 文档（真实事实查询 + 落库）。

        P0-03：await provider.project（此前漏 await，同步调用协程对象）。
        """
        if self.provider is None:
            return 0
        doc_ids = [
            row["id"] for row in
            self.repo.pending_documents_for_job(job_id)
        ]
        for doc_id in doc_ids:
            doc = self.repo.get_document(doc_id)
            if doc.get("status") != "loading":
                continue
            try:
                # 缺陷 3 修复：按文档原始 kind 恢复投影模式（dependency→imports，
                # structure→structure），禁止所有文档统一投影 structure。
                kind = str(doc.get("kind") or "structure")
                snapshot = await self.provider.project({
                    "generation_id": generation_id, "workspace_id": ws_id,
                    "mode": "imports" if kind == "dependency" else "structure",
                    "limit": 100,
                })
                graph = self._materialize(ws_id, snapshot)
                self.repo.update_document(
                    doc_id, status="ready", revision=doc["revision"] + 1,
                    generation_id=generation_id, graph=graph,
                )
                self.repo.save_revision(doc_id, doc["revision"] + 1, graph)
                self.event_bus.emit(
                    "canvas.updated", doc.get("conversation_id"),
                    canvas_id=doc_id, revision=doc["revision"] + 1,
                    status="ready",
                )
            except Exception:  # noqa: BLE001 - 投影失败是文档失败，不回滚已验证图谱
                self.repo.update_document(doc_id, status="failed")
        return len(doc_ids)

    def cancel_index(self, session_id: str, job_id: str) -> dict[str, Any]:
        """R4 取消：非终态作业可取消；终态返回 conflict。"""
        info = self._require(session_id)
        job = self.repo.get_job(job_id)
        if not job or job["workspace_id"] != str(info.get("workspace_id") or ""):
            raise KeyError("作业不存在或跨工作区")
        if job["state"] in ("ready", "failed", "cancelled", "interrupted"):
            return {"ok": False, "code": "INDEX_ALREADY_TERMINAL", "state": job["state"]}
        self.repo.update_job(job_id, "cancelled")
        self.event_bus.emit(
            "codegraph.index.finished", None,
            workspace_id=job["workspace_id"], job_id=job_id, status="cancelled",
        )
        return {"ok": True, "state": "cancelled"}

    def recover_interrupted(self) -> int:
        """R4 重启恢复：非终态作业标 interrupted（不伪造 ready）。"""
        jobs = self.repo.list_unfinished_jobs()
        for job in jobs:
            self.repo.mark_job_interrupted(job["id"])
        return len(jobs)

    def _manifest(self, root: Path) -> dict[str, Any]:
        from agent_workbench.codegraph.snapshot import build_manifest

        return build_manifest(root)

    def _manifest_hash(self, root: Path) -> str:
        from agent_workbench.codegraph.snapshot import build_manifest

        return build_manifest(root)["manifest_hash"]

    def _store_dir(self, ws_id: str, *parts: str) -> Path:
        path = self.data_root / "codegraph" / ws_id / "current"
        for part in parts:
            path = path / part
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    # ---- documents ---------------------------------------------------------

    async def open_document(self, session_id: str, *, kind: str, title: str,
                           query: dict[str, Any] | None = None,
                           job_id: str | None = None) -> dict[str, Any]:
        info = self._require(session_id)
        ws_id = str(info.get("workspace_id") or "")
        if kind not in ("structure", "dependency", "mindmap"):
            raise ValueError("kind 必须是 structure/dependency/mindmap")
        doc = self.repo.create_document(
            str(info["conversation_id"]), ws_id, kind, title.strip() or "画布",
        )
        if kind == "mindmap":
            graph = {"schema_version": 1, "nodes": [], "edges": [],
                     "truncated": False, "next_cursor": None, "warnings": []}
            self.repo.update_document(doc["id"], status="ready", revision=2,
                                     graph=graph)
            self.repo.save_revision(doc["id"], 2, graph)
            doc = self.repo.get_document(doc["id"]) or doc
            return doc
        if self.provider is None:
            self.repo.update_document(doc["id"], status="failed")
            raise ProviderUnavailable("CGC 未安装或未配置（503 CGC_UNAVAILABLE）")
        # stale：active generation 的 manifest 与当前工作树不一致 → 明确标 stale，不投影旧代。
        root_now = Path(str(info["workspace_root"])).resolve()
        active = self.repo.active_generation(ws_id)
        if active and active.get("manifest_hash") and \
                active["manifest_hash"] != self._manifest_hash(root_now):
            self.repo.update_document(doc["id"], status="stale")
            return {
                "id": doc["id"], "kind": kind, "title": doc["title"],
                "status": "stale", "revision": doc["revision"],
                "reason": "INDEX_STALE：工作区已变更，请刷新索引",
            }
        if job_id:
            job = self.repo.get_job(job_id)
            if not job or job["workspace_id"] != ws_id:
                raise ValueError("绑定作业不存在或跨工作区")
            if job["state"] not in ("ready", "failed", "cancelled", "interrupted"):
                self.repo.update_document(doc["id"], pending_job_id=job_id)
        else:
            # 默认绑定该 workspace 最近一个 ready 作业（AI 工具路径不传 job_id）
            ready = self.repo.latest_ready_job(ws_id)
            if ready:
                self.repo.update_document(doc["id"], pending_job_id=ready["id"])
        # P0-03：索引 ready → 立即投影；queued → 快速返回 loading（不等索引）
        bound = self.repo.get_document(doc["id"]).get("pending_job_id")
        if os.environ.get("AW_CANVAS_DEBUG"):
            print(f"[canvas-debug] doc={doc['id']} bound={bound}", flush=True)
        if bound:
            job = self.repo.get_job(bound)
            if job and job["state"] == "queued":
                # 索引仍在执行：立即返回 loading，canvas.opened 由工具发出；
                # 索引完成后 _run_index_job 自动投影 + canvas.updated。
                return self.repo.get_document(doc["id"]) or doc
            if job and job["state"] == "ready":
                try:
                    # provider context 幂等绑定（复用旧代时不重索引）
                    from agent_workbench.codegraph.contracts import IndexGenerationSpec

                    root = Path(str(info["workspace_root"])).resolve()
                    spec = IndexGenerationSpec(
                        workspace_id=ws_id, generation_id=job["generation_id"],
                        snapshot_root=str(root),
                        database_path=self._store_dir(ws_id, "db") / job["generation_id"] / "graph.db",
                        manifest_hash="",
                    )
                    ensure = getattr(self.provider, "ensure_ready", None)
                    if ensure is not None:
                        await ensure(spec)
                    snapshot = await self.provider.project({
                        "generation_id": job["generation_id"], "workspace_id": ws_id,
                        "mode": "imports" if kind == "dependency" else "structure",
                        "limit": 100,
                    })
                    graph = self._materialize(ws_id, snapshot)
                    self.repo.update_document(
                        doc["id"], status="ready", revision=doc["revision"] + 1,
                        generation_id=job["generation_id"], graph=graph,
                    )
                    self.repo.save_revision(doc["id"], doc["revision"] + 1, graph)
                    self.event_bus.emit(
                        "canvas.updated", doc.get("conversation_id"),
                        canvas_id=doc["id"], revision=doc["revision"] + 1, status="ready",
                    )
                except Exception as exc:  # noqa: BLE001
                    if os.environ.get("AW_CANVAS_DEBUG"):
                        print(f"[canvas-debug] 投影失败：{type(exc).__name__}: {exc}",
                              flush=True)
                    self.repo.update_document(doc["id"], status="failed")
        else:
            # 无绑定作业：
            # 1) 该 workspace 有进行中/已就绪作业 → 绑定它（P0-03：不重复受理索引）
            latest = self.repo.latest_job(ws_id)
            if latest and latest["state"] in ("queued", "snapshotting", "indexing",
                                            "validating", "ready"):
                self.repo.update_document(doc["id"], pending_job_id=latest["id"])
            # 2) active generation 已 ready → 直接投影
            active = self.repo.active_generation(ws_id)
            if active is not None and active.get("state") == "ready":
                try:
                    from agent_workbench.codegraph.contracts import IndexGenerationSpec

                    root = Path(str(info["workspace_root"])).resolve()
                    spec = IndexGenerationSpec(
                        workspace_id=ws_id, generation_id=active["id"],
                        snapshot_root=str(root),
                        database_path=self._store_dir(ws_id, "db") / active["id"] / "graph.db",
                        manifest_hash=active.get("manifest_hash") or "",
                    )
                    ensure = getattr(self.provider, "ensure_ready", None)
                    if ensure is not None:
                        await ensure(spec)
                    project_request = dict(query or {})
                    project_request.setdefault(
                        "mode", "imports" if kind == "dependency" else "structure")
                    snapshot = await self.provider.project(project_request)
                    graph = self._materialize(ws_id, snapshot)
                    self.repo.update_document(doc["id"], status="ready", revision=2,
                                     generation_id=graph["generation_id"],
                                     graph=graph)
                    self.repo.save_revision(doc["id"], 2, graph)
                except Exception as exc:  # noqa: BLE001
                    if os.environ.get("AW_CANVAS_DEBUG"):
                        print(f"[canvas-debug] 投影失败：{type(exc).__name__}: {exc}",
                              flush=True)
                    self.repo.update_document(doc["id"], status="failed")
            elif latest is None:
                # P0-03：受理新索引（后台执行），画布立即 loading 快速返回。
                # 同步 provider（测试 fake / 无后台能力）：回退同步投影。
                try:
                    idx = await self.request_index(session_id)
                    job_id = idx.get("job_id")
                    if job_id:
                        self.repo.update_document(doc["id"], pending_job_id=job_id)
                except Exception:  # noqa: BLE001
                    try:
                        project_request = dict(query or {})
                        project_request.setdefault(
                            "mode", "imports" if kind == "dependency" else "structure")
                        snapshot = await self.provider.project(project_request)
                        graph = self._materialize(ws_id, snapshot)
                        self.repo.update_document(doc["id"], status="ready", revision=2,
                                         generation_id=graph["generation_id"],
                                         graph=graph)
                        self.repo.save_revision(doc["id"], 2, graph)
                    except Exception as exc:  # noqa: BLE001
                        if os.environ.get("AW_CANVAS_DEBUG"):
                            print(f"[canvas-debug] 同步投影失败：{type(exc).__name__}: {exc}",
                                  flush=True)
                        self.repo.update_document(doc["id"], status="failed")
        return self.repo.get_document(doc["id"]) or doc

    async def search_symbols(self, session_id: str, query: str,
                            limit: int = 20) -> dict[str, Any]:
        """P0-02 真实符号搜索（provider 子串匹配，禁止空结果冒充）。"""
        info = self._require(session_id)
        if self.provider is None:
            return {"ok": False, "code": "CGC_UNAVAILABLE",
                "error": "代码图谱未安装或不可用"}
        ws_id = str(info.get("workspace_id") or "")
        result = await self.provider.search(query, limit)
        return {
            "ok": True, "query": query, "workspace_id": ws_id,
            "truncated": result.truncated,
            "results": [
                {
                    "id": n.get("id"), "kind": n.get("kind"),
                    "label": n.get("label"), "path": n.get("path"),
                    "start_line": n.get("start_line"),
                }
                for n in result.nodes
            ],
        }

    async def relations(self, session_id: str, canvas_id: str, node_id: str,
                        mode: str = "callers", depth: int = 1,
                        limit: int = 50) -> dict[str, Any]:
        """P0-02 真实关系查询：从画布文档解析节点符号名，provider BFS。"""
        info = self._require(session_id)
        if self.provider is None:
            return {"ok": False, "code": "CGC_UNAVAILABLE",
                "error": "代码图谱未安装或不可用"}
        doc = self.get_document(session_id, canvas_id)
        node = next((n for n in (doc.get("graph") or {}).get("nodes") or []
                    if n.get("id") == node_id), None)
        if node is None:
            return {"ok": False, "code": "NODE_NOT_FOUND",
                    "error": f"节点不存在：{node_id}"}
        ws_id = str(info.get("workspace_id") or "")
        result = await self.provider.relations(
            str(node.get("label") or ""), mode=mode, depth=depth, limit=limit)
        result["ok"] = True
        result["canvas_id"] = canvas_id
        result["node_id"] = node_id
        return result

    async def expand_node(self, session_id: str, canvas_id: str, node_id: str,
                          depth: int = 1, limit: int = 60) -> dict[str, Any]:
        """P0-02 节点展开：邻域子图并入画布（真实 provider 查询）。"""
        info = self._require(session_id)
        if self.provider is None:
            return {"ok": False, "code": "CGC_UNAVAILABLE",
                "error": "代码图谱未安装或不可用"}
        doc = self.get_document(session_id, canvas_id)
        node = next((n for n in (doc.get("graph") or {}).get("nodes") or []
                    if n.get("id") == node_id), None)
        if node is None:
            return {"ok": False, "code": "NODE_NOT_FOUND",
                    "error": f"节点不存在：{node_id}"}
        ws_id = str(info.get("workspace_id") or "")
        snapshot = await self.provider.expand_subgraph(
            str(node.get("label") or ""), depth=depth, limit=limit)
        new_graph = {
            "schema_version": 1,
            "generation_id": (doc.get("graph") or {}).get("generation_id"),
            "nodes": [n for n in snapshot.nodes
                      if n.get("id") not in
                      {(x.get("id")) for x in (doc.get("graph") or {}).get("nodes") or []}],
            "edges": list(snapshot.edges),
            "truncated": snapshot.truncated,
            "next_cursor": None,
            "warnings": list(snapshot.warnings),
        }
        existing = doc.get("graph") or {"nodes": [], "edges": []}
        merged = {
            "schema_version": 1,
            "generation_id": existing.get("generation_id"),
            "nodes": list(existing.get("nodes") or []) + new_graph["nodes"],
            "edges": list(existing.get("edges") or []) + new_graph["edges"],
            "truncated": bool(existing.get("truncated") or snapshot.truncated),
            "next_cursor": None,
            "warnings": list(existing.get("warnings") or []) + new_graph["warnings"],
        }
        revision = int(doc["revision"]) + 1
        self.repo.update_document(
            canvas_id, status="ready", revision=revision, graph=merged,
        )
        self.repo.save_revision(canvas_id, revision, merged)
        self.event_bus.emit(
            "canvas.updated", info.get("conversation_id"),
            canvas_id=canvas_id, revision=revision, status="ready",
        )
        return {
            "ok": True, "canvas_id": canvas_id, "revision": revision,
            "added_nodes": len(new_graph["nodes"]),
            "added_edges": len(new_graph["edges"]),
        }

    def _materialize(self, ws_id: str, snapshot: GraphSnapshot) -> dict[str, Any]:
        limit = (snapshot.nodes and MAX_NODES_PER_SNAPSHOT) or MAX_NODES_PER_SNAPSHOT
        normalized = normalize(
            ws_id, snapshot.generation_id, snapshot.nodes, limit=limit,
            edges=list(snapshot.edges),
        )
        edges = list(normalized["edges"])[:MAX_EDGES_PER_SNAPSHOT]
        return {
            "schema_version": 1,
            "generation_id": normalized["generation_id"],
            "nodes": normalized["nodes"][:MAX_NODES_PER_SNAPSHOT],
            "edges": edges[:MAX_EDGES_PER_SNAPSHOT],
            "truncated": normalized["truncated"],
            "next_cursor": normalized["next_cursor"],
            "warnings": list(normalized["warnings"]) + list(snapshot.warnings),
        }

    def get_document(self, session_id: str, doc_id: str) -> dict[str, Any]:
        info = self._require(session_id)
        doc = self.repo.get_document(doc_id)
        if not doc:
            raise KeyError("画布不存在")
        if doc["conversation_id"] != str(info["conversation_id"]):
            raise PermissionError("画布不属于当前会话")
        return doc

    # ---- 双向会话上下文注入（规格 §12）----------------------------------

    def validate_canvas_refs(self, session_id: str, refs: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        """服务端核验画布节点引用：owner/workspace/read、revision、generation、节点存在。"""
        if not refs:
            return []
        info = self._require(session_id)
        cleaned: list[dict[str, Any]] = []
        for ref in refs[:10]:
            doc = self.repo.get_document(str(ref.get("canvas_id") or ""))
            if not doc or doc["conversation_id"] != str(info["conversation_id"]):
                raise _conflict("画布引用不存在或不属于当前会话")
            if int(ref.get("canvas_revision") or 0) != int(doc["revision"]):
                raise _conflict("画布引用已过期，请刷新后重试")
            node = ((doc.get("graph") or {}).get("nodes") or [])
            node = next((n for n in node if n.get("id") == str(ref.get("node_id") or "")), None)
            if not node:
                raise _conflict("画布节点不存在")
            raw_path = (node.get("source_refs") or [{}])[0].get("relative_path") or ""
            # CGC pretty-printer 会在路径值中间插入真实换行——归一化。
            relative_path = str(raw_path).replace("\r", "").replace("\n", "")
            cleaned.append({
                "canvas_id": doc["id"], "node_id": node["id"],
                "canvas_revision": doc["revision"],
                "generation_id": doc.get("generation_id"),
                "label": node.get("label"), "kind": node.get("kind"),
                "relative_path": relative_path,
            })
        return cleaned

    # ---- patch (business graph only) ---------------------------------------

    def patch_document(self, session_id: str, doc_id: str, *,
                       request_id: str, expected_revision: int,
                       ops: list[dict[str, Any]]) -> dict[str, Any]:
        self._require_canvas_edit(session_id)
        if len(ops) > MAX_OPS_PER_PATCH:
            raise ValueError(f"单次最多 {MAX_OPS_PER_PATCH} 个操作")
        doc = self.get_document(session_id, doc_id)
        graph = doc.get("graph") or {"nodes": [], "edges": []}
        request_hash = self._hash_request({"request_id": request_id, "ops": ops})
        prior = self.repo.prior_operation(
            str(doc["conversation_id"]), request_id, request_hash,
        )
        if prior is not None:
            return prior
        if len(ops) == 1 and ops[0].get("op") == "undo_last":
            prev_graph = self.repo.revision_graph(doc_id, int(doc["revision"]) - 1)
            if prev_graph is None:
                raise _conflict("没有可撤销的上一版本")
            revision = int(doc["revision"]) + 1
            if not self.repo.cas_document(doc_id, expected_revision, revision=revision,
                                        graph=json.dumps(prev_graph, ensure_ascii=False),
                                        status="ready"):
                raise _revision_conflict()
            self.repo.save_revision(doc_id, revision, prev_graph)
            response = {"canvas_id": doc_id, "revision": revision,
                       "node_count": len(prev_graph.get("nodes") or []),
                       "edge_count": len(prev_graph.get("edges") or [])}
            self.repo.remember_operation(
                str(doc["conversation_id"]), request_id, request_hash, response,
            )
            return response
        try:
            revision = self._apply_ops(graph, ops, base_revision=int(doc["revision"]))
        except ValueError as exc:
            raise _conflict(str(exc)) from exc
        if not self.repo.cas_document(doc_id, expected_revision, revision=revision,
                                      graph=json.dumps(graph, ensure_ascii=False),
                                      status="ready"):
            raise _revision_conflict()
        self.repo.save_revision(doc_id, revision, graph)
        response = {"canvas_id": doc_id, "revision": revision,
                    "node_count": len(graph["nodes"]),
                    "edge_count": len(graph["edges"])}
        self.repo.remember_operation(
            str(doc["conversation_id"]), request_id, request_hash, response,
        )
        return response

    def _apply_ops(self, graph: dict[str, Any], ops: list[dict[str, Any]],
                   *, base_revision: int) -> int:
        nodes = list(graph.get("nodes") or [])
        edges = list(graph.get("edges") or [])
        by_id = {node["id"]: node for node in nodes}
        next_revision = int(base_revision) + 1
        for op in ops:
            kind = op.get("op")
            if kind == "add_business_node":
                node_id = op.get("node_id") or f"b_{len(nodes)}"
                nodes.append({
                    "id": node_id, "kind": op.get("kind", "business"),
                    "label": str(op.get("label") or "节点"), "origin": "user",
                    "source_refs": [], "business": True,
                })
            elif kind == "rename_business_node":
                node = by_id.get(op.get("node_id"))
                if not node or not node.get("business"):
                    raise ValueError("只能重命名业务节点")
                node["label"] = str(op.get("label") or node["label"])
            elif kind == "remove_business_node":
                cascade = bool(op.get("cascade"))
                node = by_id.get(op.get("node_id"))
                if not node or not node.get("business"):
                    raise ValueError("只能删除业务节点")
                children = [e for e in edges if e.get("source") == node["id"]
                            and e.get("kind") == "business_child"]
                if children and not cascade:
                    raise ValueError("非空业务子树需要 cascade:true")
                nodes = [n for n in nodes if n["id"] != node["id"]]
                edges = [
                    e for e in edges
                    if e.get("target") != node["id"]
                    and (cascade or not (e.get("source") == node["id"]))
                ]
            elif kind == "undo_last":
                # undo 必须独立操作：在 patch_document 里按上一版 graph 恢复。
                raise ValueError("undo_last 必须作为唯一操作提交")
            else:
                raise ValueError(f"不支持的操作：{kind}")
        graph["nodes"] = nodes
        graph["edges"] = edges
        graph["revision_meta"] = {"revision": next_revision}
        return next_revision


class _conflict(ValueError):
    """业务操作校验失败 → 409。"""


def _revision_conflict() -> _conflict:
    return _conflict("REVISION_CONFLICT")
