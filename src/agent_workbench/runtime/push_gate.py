"""System-controlled push gate for the single-writer Stage-Gate flow.

Only this service executes ``git push`` (or the local integration fallback).
Writer sessions are denied ``git push`` at the tool boundary; pushing requires:
all stages passed + independent review/verifier pass + commit-bound artifacts +
unchanged locked baseline tests. Pushes are recorded as ``stage_events`` with a
deterministic idempotency key; force pushes are never issued. A post-push
problem is handled by ``git revert`` + a fresh gate cycle.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import posixpath
import re
import subprocess
from pathlib import Path
from typing import Any, Callable

from agent_workbench.domain.entities import utc_now
from agent_workbench.runtime.verification import baseline_integrity_check
from agent_workbench.utils.git_policy import is_force_push_args

PUSH_EVENT_KINDS = (
    "artifact.pushed", "artifact.push_failed", "artifact.reverted",
    "gate.passed", "gate.blocked",
)
_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")


class PushGateError(ValueError):
    """Gate conditions not met or system git operation failed (HTTP 409/400)."""


class GitResult:
    def __init__(self, returncode: int, stdout: str, stderr: str, stdout_bytes: bytes = b""):
        self.returncode = int(returncode)
        self.stdout = stdout
        self.stderr = stderr
        self.stdout_bytes = stdout_bytes

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    def brief(self) -> str:
        text = (self.stderr or self.stdout or "").strip()
        return text[-600:] if text else f"exit={self.returncode}"


def run_git(args: list[str], cwd: Path, *, timeout: float = 90.0, binary: bool = False) -> GitResult:
    """Run git without a shell. Never allows interactive credential prompts."""
    if any(str(a) in ("--force", "-f") or str(a).startswith("--force-with-lease") for a in args):
        raise PushGateError("禁止 force push：push gate 只允许快进推送")
    env = dict(os.environ)
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    env.setdefault("LC_ALL", "C")
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True, timeout=timeout, env=env,
        text=not binary, encoding=None if binary else "utf-8", errors=None if binary else "replace",
    )
    out = proc.stdout if binary else (proc.stdout or "")
    err = proc.stderr if binary else (proc.stderr or "")
    return GitResult(
        proc.returncode,
        "" if binary else str(out),
        "" if binary else str(err),
        bytes(out) if binary else b"",
    )


def _git_stdout(args: list[str], cwd: Path, timeout: float = 30.0) -> str | None:
    try:
        res = run_git(args, cwd, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return res.stdout.strip() if res.ok else None


def repo_root_for_path(path: Path) -> Path | None:
    top = _git_stdout(["rev-parse", "--show-toplevel"], path)
    if not top:
        return None
    try:
        return Path(top).resolve()
    except OSError:
        return None


def validate_repo_mapping(workspace_path: str | None, repo_root: str | None, repo_required: bool) -> tuple[Path | None, Path | None]:
    """Map workspace -> git repo. A: workspace == repo root; B: workspace inside repo root."""
    ws_raw = str(workspace_path or "").strip()
    root_raw = str(repo_root or "").strip()
    ws = Path(ws_raw).expanduser().resolve() if ws_raw else None
    root = Path(root_raw).expanduser().resolve() if root_raw else ws
    if not repo_required and not root_raw:
        return ws, None
    if ws is None:
        raise ValueError("repo_required=true 时必须设置 workspace_path")
    if not ws.is_dir():
        raise ValueError(f"workspace_path 不存在或不是目录：{ws}")
    if root is None or not root.is_dir():
        raise ValueError(f"repo_root 不存在或不是目录：{root}")
    top = repo_root_for_path(root)
    if top is None:
        raise ValueError(f"repo_root 不是 git 仓库：{root}")
    if top != root:
        raise ValueError(f"repo_root 必须是 git 仓库根目录（{root} 的仓库根是 {top}）")
    try:
        ws.relative_to(root)
    except ValueError as exc:
        raise ValueError("workspace_path 必须位于 repo_root 内") from exc
    return ws, root


def _workspace_scope(workspace: Path | None, repo_root: Path) -> str:
    if workspace is None:
        return "."
    try:
        return workspace.resolve().relative_to(repo_root.resolve()).as_posix() or "."
    except ValueError:
        return "."


def _ref_commit(value: Any) -> str | None:
    text = str(value or "").strip()
    if _SHA_RE.match(text) and len(text) >= 7:
        return text.lower()
    return None


class PushGateService:
    def __init__(
        self,
        repo: Any,
        *,
        planning: Any | None = None,
        event_bus: Any | None = None,
        git_runner: Callable[..., GitResult] = run_git,
    ):
        self.repo = repo
        self.planning = planning
        self.event_bus = event_bus
        self._run_git = git_runner
        self._lock = asyncio.Lock()

    # ---- mapping ---------------------------------------------------------
    def mapping(self, task_id: str) -> dict[str, Any]:
        task = self.repo.tasks.get(task_id)
        if task is None:
            raise KeyError("任务不存在")
        group = None
        try:
            gid = self.repo.planning.group_id_for_task(task_id)
            group = self.repo.groups.get(gid) if gid else None
        except Exception:  # noqa: BLE001
            group = None
        workspace_raw = getattr(group, "workspace_path", None) if group is not None else None
        if not workspace_raw:
            owner = self.repo.sessions.get(task.owner_session_id) if task.owner_session_id else None
            workspace_raw = getattr(owner, "workspace_path", None)
        repo_raw = getattr(task, "repo_root", None) or (getattr(group, "repo_root", None) if group else None) or workspace_raw
        return {
            "workspace_path": workspace_raw,
            "repo_root": repo_raw,
            "repo_required": bool(getattr(task, "repo_required", False)),
            "push_remote": getattr(task, "push_remote", None) or "origin",
            "push_branch": getattr(task, "push_branch", None),
            "auto_push_on_pass": bool(getattr(task, "auto_push_on_pass", False)),
        }

    def set_mapping(
        self,
        task_id: str,
        *,
        repo_root: str | None = None,
        repo_required: bool = False,
        push_remote: str = "origin",
        push_branch: str | None = None,
        auto_push_on_pass: bool = False,
    ) -> dict[str, Any]:
        task = self.repo.tasks.get(task_id)
        if task is None:
            raise KeyError("任务不存在")
        current = self.mapping(task_id)
        ws_raw = current.get("workspace_path")
        if not ws_raw and repo_root:
            ws_raw = repo_root
        ws, root = validate_repo_mapping(ws_raw, repo_root or current.get("repo_root"), bool(repo_required))
        if root is None and repo_root:
            raise ValueError("repo_root 不是 git 仓库根目录")
        remote = str(push_remote or "origin").strip() or "origin"
        branch = str(push_branch or "").strip() or None
        if branch and branch.startswith("-"):
            raise ValueError("push_branch 非法")
        updated = self.repo.tasks.set_repo_mapping(
            task_id, repo_root=str(root) if root else None, repo_required=bool(repo_required),
            push_remote=remote, push_branch=branch,
            auto_push_on_pass=bool(auto_push_on_pass),
        )
        try:
            group_id = self.repo.planning.group_id_for_task(task_id)
            group = self.repo.groups.get(group_id) if group_id else None
            if group is not None:
                group.repo_root = str(root) if root else None
                group.repo_required = bool(repo_required)
                self.repo.groups.update(group)
        except Exception:  # noqa: BLE001 - task mapping is authoritative
            pass
        return {
            **self.mapping(task_id),
            "updated_at": getattr(updated, "updated_at", utc_now()),
        }

    # ---- gate evaluation -------------------------------------------------
    def _events(self, task_id: str, kinds: tuple[str, ...] | list[str]) -> list[dict[str, Any]]:
        try:
            return self.repo.planning.find_stage_events_by_kind(task_id, list(kinds))
        except Exception:  # noqa: BLE001
            return []

    def _baseline_check_in_commit(
        self, repo_root: Path, workspace: Path | None, commit: str, baseline: dict[str, Any],
    ) -> list[str]:
        errors: list[str] = []
        scoped = _workspace_scope(workspace, repo_root)
        locked = dict(baseline.get("hashes") or {})
        base_commit = str(baseline.get("commit_sha") or baseline.get("baseline_commit") or "").strip()
        if base_commit:
            verify = self._run_git(["cat-file", "-e", f"{base_commit}^{{commit}}"], repo_root, timeout=20)
            if verify.ok:
                pathspecs = [
                    posixpath.normpath(posixpath.join(scoped, rel)) if scoped != "." else rel
                    for rel in locked
                ]
                if pathspecs:
                    diff = self._run_git(
                        ["diff", "--name-only", base_commit, commit, "--", *pathspecs],
                        repo_root, timeout=20,
                    )
                    if diff.ok:
                        changed = [ln.strip() for ln in diff.stdout.splitlines() if ln.strip()]
                        errors.extend(f"基线测试在提交中被修改：{p}" for p in changed)
                        return errors
        for rel, expected in locked.items():
            key = posixpath.normpath(posixpath.join(scoped, rel)) if scoped != "." else rel
            if key.startswith("../"):
                errors.append(f"baseline 路径越界：{rel}")
                continue
            if expected == "empty_dir":
                continue
            if expected == "missing":
                res = self._run_git(["cat-file", "-e", f"{commit}:{key}"], repo_root, timeout=20)
                if res.ok:
                    errors.append(f"基线文件应不存在但提交中存在：{rel}")
                continue
            res = self._run_git(["show", f"{commit}:{key}"], repo_root, timeout=20, binary=True)
            if not res.ok:
                errors.append(f"提交中缺少基线文件：{rel}")
                continue
            # Fallback when no baseline commit was recorded: compare normalized
            # content with the locked worktree file (tolerates CRLF/autocrlf).
            work = workspace / rel if workspace is not None else None
            if work is not None and work.is_file():
                blob_norm = res.stdout_bytes.replace(b"\r\n", b"\n")
                work_norm = work.read_bytes().replace(b"\r\n", b"\n")
                if blob_norm != work_norm:
                    errors.append(f"提交中的基线测试与锁定工作区不一致：{rel}")
            else:
                actual = hashlib.sha256(res.stdout_bytes).hexdigest()
                if actual != expected:
                    errors.append(f"提交中的基线测试被修改：{rel}")
        return errors

    def check_gate(self, task_id: str, *, sync: dict[str, Any] | None = None) -> dict[str, Any]:
        task = self.repo.tasks.get(task_id)
        if task is None:
            raise KeyError("任务不存在")
        mapping = self.mapping(task_id)
        result: dict[str, Any] = {
            "enabled": bool(mapping["repo_required"]),
            "eligible": False,
            "ok": False,
            "all_passed": False,
            "reasons": [],
            "reason_codes": [],
            "blocked": False,
            "commit": None,
            "remote": mapping["push_remote"],
            "branch": mapping["push_branch"],
            "repo_root": mapping["repo_root"],
            "workspace_path": mapping["workspace_path"],
            "workspace_scope": ".",
            "stages": [],
        }
        reasons: list[str] = result["reasons"]
        reason_codes: list[str] = result["reason_codes"]

        def add_reason(code: str | None, text: str) -> None:
            reasons.append(text)
            if code and code not in reason_codes:
                reason_codes.append(code)

        if not mapping["repo_required"]:
            add_reason("repo_required_false", "repo_required=false（未启用 push 门禁）")
            return result
        try:
            ws, root = validate_repo_mapping(
                mapping["workspace_path"], mapping["repo_root"], True,
            )
        except ValueError as exc:
            add_reason("repo_mapping_invalid", f"repo 映射无效：{exc}")
            return result
        assert ws is not None and root is not None
        result["repo_root"] = str(root)
        result["workspace_path"] = str(ws)
        result["workspace_scope"] = _workspace_scope(ws, root)

        if self.planning is None:
            add_reason("planning_unavailable", "planning 服务未挂载")
            return result
        if sync is None:
            sync = self.planning.get_stage_sync(task_id, include_push=False)
        stages = sync.get("stages") or []
        if not stages:
            add_reason("stages_not_planned", "尚未规划阶段")
            return result
        result["stages"] = [
            {"stage_id": s.get("stage_id"), "status": s.get("status"), "revision": s.get("current_revision")}
            for s in stages
        ]
        result["all_passed"] = bool(stages) and all(s.get("status") == "passed" for s in stages)
        if not result["all_passed"]:
            add_reason("stages_incomplete", "存在未 passed 的阶段（当前任务列表未全部通过）")

        stage_commits: list[tuple[dict[str, Any], str]] = []
        for stage in sorted(stages, key=lambda s: int(s.get("seq") or 0)):
            sid = str(stage.get("stage_id") or "")
            rev = int(stage.get("current_revision") or 0)
            producer = str(stage.get("producer_session_id") or "") or None
            reviewer = str(stage.get("reviewer_session_id") or "") or None
            verifier = str(stage.get("verifier_session_id") or "") or None
            three_role = bool(verifier)
            if producer and reviewer and producer == reviewer:
                add_reason(
                    "producer_equals_reviewer_or_verifier_config",
                    f"{sid}: 配置冲突：producer 与 reviewer/verifier 不能为同一会话（{producer}）",
                )
            if three_role:
                if producer and verifier == producer:
                    add_reason(
                        "producer_equals_verifier_config",
                        f"{sid}: 配置冲突：producer 与 Verifier B 不能为同一会话（{producer}）",
                    )
                if reviewer and verifier == reviewer:
                    add_reason(
                        "reviewer_equals_verifier_config",
                        f"{sid}: 配置冲突：Reviewer A 与 Verifier B 不能为同一会话（{reviewer}）",
                    )
            reviews = [r for r in (stage.get("reviews") or []) if int(r.get("revision") or 0) == rev]
            reports = [
                r for r in (stage.get("verification_reports") or [])
                if int(r.get("revision") or 0) == rev
            ]
            if three_role:
                reviewer_review = next(
                    (r for r in reversed(reviews) if str(r.get("gate_role") or "verifier") == "reviewer"),
                    None,
                )
                verifier_review = next(
                    (r for r in reversed(reviews) if str(r.get("gate_role") or "verifier") == "verifier"),
                    None,
                )
                if reviewer_review is None or reviewer_review.get("decision") != "pass":
                    add_reason(f"reviewer_review_pass_missing:{sid}", f"{sid}: 缺少 Reviewer A 当前 revision 的 pass 签字")
                else:
                    actor = str(reviewer_review.get("actor") or "")
                    if not reviewer or actor != reviewer or (producer and actor == producer):
                        add_reason(
                            "reviewer_actor_not_bound",
                            f"{sid}: Reviewer A 签字必须由绑定的独立 reviewer 提交（actor={actor or 'missing'}）",
                        )
                if verifier_review is None or verifier_review.get("decision") != "pass":
                    add_reason(f"verifier_review_pass_missing:{sid}", f"{sid}: 缺少 Verifier B 当前 revision 的 pass 签字")
                else:
                    actor = str(verifier_review.get("actor") or "")
                    if not verifier or actor != verifier or (producer and actor == producer) or (reviewer and actor == reviewer):
                        add_reason(
                            "verifier_actor_not_bound",
                            f"{sid}: Verifier B 签字必须由绑定的独立 verifier 提交（actor={actor or 'missing'}）",
                        )
                reviewer_report = next(
                    (r for r in reversed(reports) if str(r.get("gate_role") or "verifier") == "reviewer"),
                    None,
                )
                verifier_report = next(
                    (r for r in reversed(reports) if str(r.get("gate_role") or "verifier") == "verifier"),
                    None,
                )
                if reviewer_report is None:
                    add_reason(f"reviewer_report_missing:{sid}", f"{sid}: 缺少 Reviewer A 测试/结论报告")
                else:
                    if reviewer_report.get("decision") != "pass" or not reviewer_report.get("objective_passed"):
                        add_reason(
                            f"reviewer_report_not_passed:{sid}",
                            f"{sid}: Reviewer A 报告未 pass 或客观检查未通过",
                        )
                    if not reviewer_report.get("checks"):
                        add_reason(f"reviewer_checks_missing:{sid}", f"{sid}: Reviewer A 报告缺少真实测试 check")
                    r_actor = reviewer_report.get("actor_session_id")
                    if not r_actor or (reviewer and r_actor != reviewer) or (producer and r_actor == producer):
                        add_reason(
                            "reviewer_report_actor_not_bound",
                            f"{sid}: Reviewer A 报告 actor 未绑定到独立 reviewer",
                        )
                    failed_checks = [
                        c.get("name") or c.get("cmd") or "check"
                        for c in (reviewer_report.get("checks") or [])
                        if int(c.get("exit_code", 1)) != 0
                    ]
                    if failed_checks:
                        add_reason(
                            f"objective_checks_failed:{sid}",
                            f"{sid}: 客观检查失败：{', '.join(str(x) for x in failed_checks[:4])}",
                        )
                if verifier_report is None:
                    add_reason(f"verifier_report_missing:{sid}", f"{sid}: 缺少 Verifier B 完成度验证报告")
                else:
                    if verifier_report.get("decision") != "pass":
                        add_reason(
                            f"verifier_report_not_passed:{sid}",
                            f"{sid}: Verifier B 完成度报告未 pass",
                        )
                    if verifier_report.get("causal_passed") is not True:
                        add_reason(
                            f"verifier_causal_failed:{sid}",
                            f"{sid}: Verifier B 因果/完成度检查未通过",
                        )
                    v_actor = verifier_report.get("actor_session_id")
                    if not v_actor or (verifier and v_actor != verifier) or (producer and v_actor == producer) or (reviewer and v_actor == reviewer):
                        add_reason(
                            "verifier_actor_missing",
                            f"{sid}: Verifier B 报告 actor 未绑定到独立 verifier",
                        )
            else:
                latest_review = reviews[-1] if reviews else None
                if latest_review is None or latest_review.get("decision") != "pass":
                    add_reason(f"review_pass_missing:{sid}", f"{sid}: 缺少当前 revision 的 review pass")
                else:
                    actor = str(latest_review.get("actor") or "")
                    if producer and actor == producer:
                        add_reason(
                            "producer_equals_reviewer_legacy",
                            f"{sid}: producer 自审不具权威（review actor=producer）",
                        )
                latest_report = reports[-1] if reports else None
                if latest_report is None:
                    add_reason(f"verifier_report_missing:{sid}", f"{sid}: 缺少独立 verifier 报告")
                else:
                    if latest_report.get("decision") != "pass" or not latest_report.get("objective_passed"):
                        add_reason(
                            f"verifier_report_not_passed:{sid}",
                            f"{sid}: verifier 报告未 pass 或客观检查未通过",
                        )
                    vactor = latest_report.get("actor_session_id")
                    if not vactor:
                        add_reason(
                            "verifier_actor_missing",
                            f"{sid}: verifier 报告缺少 actor，无法确认独立性",
                        )
                    elif producer and vactor == producer:
                        add_reason(
                            "producer_equals_verifier_legacy",
                            f"{sid}: verifier 必须独立于 producer（producer_equals_verifier_legacy）",
                        )
                    # 客观 exit code 权威：任一 check 非 0 不得 pass
                    failed_checks = [
                        c.get("name") or c.get("cmd") or "check"
                        for c in (latest_report.get("checks") or [])
                        if int(c.get("exit_code", 1)) != 0
                    ]
                    if failed_checks:
                        add_reason(
                            f"objective_checks_failed:{sid}",
                            f"{sid}: 客观检查失败：{', '.join(str(x) for x in failed_checks[:4])}",
                        )

            artifacts = [
                a for a in (stage.get("artifacts") or [])
                if int(a.get("revision") or 0) == rev
            ]
            artifact = artifacts[-1] if artifacts else None
            commit = None
            if artifact:
                commit = _ref_commit(artifact.get("commit_sha")) or _ref_commit(artifact.get("ref"))
            if not commit:
                # No-diff review/confirmation stages explicitly opted out of substantive
                # changes do not need to bind a new commit.
                if bool(stage.get("substantive_change_required", True)):
                    add_reason(
                        f"artifact_commit_missing:{sid}",
                        f"{sid}: artifact 未绑定 commit（需要 commit_sha 或 7-40 位 commit ref）",
                    )
            else:
                exists = self._run_git(["cat-file", "-e", f"{commit}^{{commit}}"], root, timeout=20)
                if not exists.ok:
                    add_reason(f"commit_not_found:{sid}", f"{sid}: commit 不存在于仓库：{commit}")
                else:
                    stage_commits.append((stage, commit))

            # 基线测试在工作区与候选 commit 中都不得被改
            baseline = None
            try:
                baseline = self.repo.planning.get_stage_baseline(sid)
            except Exception:  # noqa: BLE001
                baseline = None
            if baseline is not None:
                work_check = baseline_integrity_check(baseline, ws)
                if work_check and int(work_check.get("exit_code", 1)) != 0:
                    changed = work_check.get("changed_files") or []
                    add_reason(
                        f"baseline_modified_workspace:{sid}",
                        f"{sid}: 工作区基线测试被修改：{', '.join(changed[:6])}",
                    )
                if commit:
                    for msg in self._baseline_check_in_commit(root, ws, commit, baseline):
                        add_reason(f"baseline_modified_commit:{sid}", f"{sid}: {msg}")

        final_commit = stage_commits[-1][1] if stage_commits else None
        if final_commit:
            for stage, commit in stage_commits[:-1]:
                anc = self._run_git(["merge-base", "--is-ancestor", commit, final_commit], root, timeout=20)
                if not anc.ok:
                    add_reason(
                        f"commit_not_ancestor:{stage.get('stage_id')}",
                        f"{stage.get('stage_id')}: commit {commit} 不是最终提交 {final_commit} 的祖先",
                    )
        if final_commit:
            result["commit"] = self._resolve_commit(final_commit, root)
        if not result["branch"]:
            branch = _git_stdout(["symbolic-ref", "--short", "HEAD"], root)
            result["branch"] = branch or "main"
        result["eligible"] = not reasons
        result["ok"] = result["eligible"]
        result["blocked"] = not result["ok"]
        return result

    def _resolve_commit(self, rev: str, root: Path) -> str:
        resolved = _git_stdout(["rev-parse", "--verify", f"{rev}^{{commit}}"], root)
        return (resolved or rev).lower()

    def _pushed_events(self, task_id: str) -> list[dict[str, Any]]:
        return self._events(task_id, ["artifact.pushed"])

    def _existing_push(self, task_id: str, key: str) -> dict[str, Any] | None:
        for event in reversed(self._pushed_events(task_id)):
            if str((event.get("payload") or {}).get("idempotency_key") or "") == key:
                return event
        return None

    def inspect(self, task_id: str, *, sync: dict[str, Any] | None = None) -> dict[str, Any]:
        gate = self.check_gate(task_id, sync=sync)
        events = self._events(task_id, PUSH_EVENT_KINDS)
        latest = events[-1] if events else None
        last_pushed = next((e for e in reversed(events) if e.get("kind") == "artifact.pushed"), None)
        return {
            **gate,
            "latest_event": latest,
            "last_pushed": last_pushed,
            "events": events,
        }

    # ---- push ------------------------------------------------------------
    async def _system_push(self, root: Path, remote: str, branch: str, commit: str) -> dict[str, Any]:
        if not branch or branch.startswith("-"):
            raise PushGateError(f"非法目标分支：{branch}")
        # 1) remote exists? no remote -> local integration branch fallback
        has_remote = (run_git(["remote", "get-url", remote], root, timeout=20).ok)
        if has_remote:
            refspec = f"{commit}:refs/heads/{branch}"
            args = ["push", remote, refspec]
            if is_force_push_args(args):
                raise PushGateError("禁止 force push")
            res = await asyncio.to_thread(self._run_git, args, root, timeout=120.0)
            if not res.ok:
                raise PushGateError(f"git push 失败：{res.brief()}")
            return {"mode": "remote", "remote": remote, "branch": branch, "remote_ref": f"{remote}/{branch}"}
        # 2) no remote: local integration branch update (fast-forward only)
        integration = branch
        cur = _git_stdout(["symbolic-ref", "--short", "HEAD"], root)
        head = _git_stdout(["rev-parse", "HEAD"], root)
        existed = self._run_git(["rev-parse", "--verify", f"refs/heads/{integration}"], root, timeout=20).ok
        if existed:
            old = _git_stdout(["rev-parse", f"refs/heads/{integration}"], root)
            if old == commit:
                return {"mode": "local", "remote": None, "branch": integration, "remote_ref": f"local:{integration}",
                        "note": "集成分支已指向该提交"}
            anc = self._run_git(["merge-base", "--is-ancestor", old or "", commit], root, timeout=20)
            if not anc.ok:
                raise PushGateError("本地集成分支更新不是 fast-forward（禁止 force）")
            if cur == integration and head != commit:
                raise PushGateError("目标集成分支当前已检出且工作区 HEAD 与候选 commit 不一致")
        res = await asyncio.to_thread(
            self._run_git, ["branch", "-f", integration, commit], root, timeout=30.0,
        )
        if not res.ok:
            raise PushGateError(f"更新本地集成分支失败：{res.brief()}")
        return {"mode": "local", "remote": None, "branch": integration, "remote_ref": f"local:{integration}",
                "note": "无 remote，降级为更新本地集成分支（快进）"}

    async def push(self, task_id: str, *, auto: bool = False) -> dict[str, Any]:
        async with self._lock:
            gate = self.check_gate(task_id)
            if not gate.get("enabled"):
                return {"status": "skipped", "reason": "repo_required=false", "gate": gate, "event": None}
            if not gate.get("all_passed"):
                return {"status": "not_ready", "reasons": gate.get("reasons") or [], "gate": gate, "event": None}
            if not gate.get("ok"):
                await self._record_gate_event(task_id, gate)
                payload = {
                    "stage_id": (gate.get("stages") or [{}])[-1].get("stage_id"),
                    "commit": gate.get("commit"),
                    "reasons": gate.get("reasons") or [],
                    "reason_codes": gate.get("reason_codes") or [],
                    "remote": gate.get("remote"),
                    "branch": gate.get("branch"),
                    "auto": auto,
                    "idempotency_key": f"push-fail:{task_id}:{gate.get('commit') or 'none'}:{(gate.get('reasons') or ['unknown'])[0][:80]}",
                }
                events = await self._record_failure(task_id, payload)
                return {"status": "failed", "reasons": gate.get("reasons") or [], "gate": gate, "events": events}
            root = Path(gate["repo_root"])
            remote = str(gate.get("remote") or "origin")
            branch = str(gate.get("branch") or "main")
            commit = str(gate["commit"])
            key = f"push:{task_id}:{commit}:{remote}:{branch}"
            existing = self._existing_push(task_id, key)
            if existing is not None:
                return {"status": "already_pushed", "gate": gate, "event": existing, "idempotency_key": key}
            try:
                outcome = await self._system_push(root, remote, branch, commit)
            except PushGateError as exc:
                payload = {
                    "stage_id": (gate.get("stages") or [{}])[-1].get("stage_id"),
                    "commit": commit, "reasons": [str(exc)], "remote": remote, "branch": branch,
                    "auto": auto, "idempotency_key": f"push-fail:{task_id}:{commit}:{remote}:{branch}",
                }
                events = await self._record_failure(task_id, payload)
                return {"status": "failed", "reasons": [str(exc)], "gate": gate, "events": events}
            payload = {
                "stage_id": (gate.get("stages") or [{}])[-1].get("stage_id"),
                "commit": commit,
                "remote": outcome.get("remote"),
                "remote_ref": outcome.get("remote_ref"),
                "branch": branch,
                "mode": outcome.get("mode"),
                "note": outcome.get("note"),
                "workspace_path": gate.get("workspace_path"),
                "workspace_scope": gate.get("workspace_scope"),
                "repo_root": gate.get("repo_root"),
                "idempotency_key": key,
                "pushed_at": utc_now(),
                "auto": auto,
            }
            await self._record_gate_event(task_id, gate, auto=auto)
            event = await self._append_event(task_id, "artifact.pushed", payload, event_id=key)
            return {"status": "pushed", "gate": gate, "event": event, "idempotency_key": key}

    async def _append_event(self, task_id: str, kind: str, payload: dict[str, Any], *, event_id: str | None = None) -> dict[str, Any] | None:
        if self.planning is None:
            return None
        result = await self.planning.append_system_event_async(
            task_id, kind=kind, payload=payload, event_id=event_id,
        )
        events = result.get("events") or []
        return events[0] if events else None

    async def _record_failure(self, task_id: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
        if self.planning is None:
            return []
        return await self.planning.record_push_failure_and_rework(
            task_id, stage_id=str(payload.get("stage_id") or ""), payload=payload,
        )

    async def maybe_auto_push(self, task_id: str) -> dict[str, Any]:
        task = self.repo.tasks.get(task_id)
        if task is None or not getattr(task, "repo_required", False):
            return {"status": "skipped"}
        gate = self.check_gate(task_id)
        if not gate.get("enabled"):
            return {"status": "skipped", "gate": gate}
        if not gate.get("all_passed"):
            return {"status": "skipped", "reason": "stages_incomplete", "gate": gate}
        # 门禁结论（通过/阻塞）是事件级同步的一部分：即使未开启自动 push，
        # 也让时间线能直接看到 gate.passed / gate.blocked。
        verdict_event = await self._record_gate_event(task_id, gate)
        if not getattr(task, "auto_push_on_pass", False):
            return {
                "status": "skipped", "reason": "auto_push_disabled",
                "gate": gate, "event": verdict_event,
            }
        return await self.push(task_id, auto=True)

    async def _record_gate_event(
        self, task_id: str, gate: dict[str, Any], *, auto: bool = False,
    ) -> dict[str, Any] | None:
        """Record gate.passed / gate.blocked idempotently for the timeline."""
        if self.planning is None:
            return None
        kind = "gate.passed" if gate.get("ok") else "gate.blocked"
        commit = str(gate.get("commit") or "none")
        codes = list(gate.get("reason_codes") or [])
        reasons = list(gate.get("reasons") or [])
        # 去重签名只使用稳定 reason_codes（含 stage 维度），reasons 仅作展示文本：
        # 同一阻塞原因换路径/sha/自由文本不会刷屏；原因 code 变化才产生新事件。
        signature = hashlib.sha1(
            json.dumps(sorted(str(c) for c in codes), ensure_ascii=False).encode("utf-8")
        ).hexdigest()[:10]
        event_id = f"gate:{kind}:{task_id}:{commit}:{signature}"
        existing = [
            e for e in self._events(task_id, [kind])
            if str(e.get("event_id") or "") == event_id
        ]
        if existing:
            return existing[0]
        task = self.repo.tasks.get(task_id)
        payload = {
            "stage_id": (gate.get("stages") or [{}])[-1].get("stage_id"),
            "commit": gate.get("commit"),
            "remote": gate.get("remote"),
            "branch": gate.get("branch"),
            "reasons": reasons,
            "reason_codes": codes,
            "ok": bool(gate.get("ok")),
            "auto_push_on_pass": bool(getattr(task, "auto_push_on_pass", False)),
            "auto": auto,
        }
        return await self._append_event(task_id, kind, payload, event_id=event_id)

    # ---- revert ----------------------------------------------------------
    async def revert(self, task_id: str, commit: str, reason: str = "") -> dict[str, Any]:
        async with self._lock:
            task = self.repo.tasks.get(task_id)
            if task is None:
                raise KeyError("任务不存在")
            mapping = self.mapping(task_id)
            try:
                _, root = validate_repo_mapping(mapping["workspace_path"], mapping["repo_root"], True)
            except ValueError as exc:
                raise PushGateError(f"repo 映射无效：{exc}") from exc
            assert root is not None
            events = self._events(task_id, ["artifact.reverted"])
            revert_key = f"revert:{task_id}:{commit}"
            for event in reversed(events):
                if (event.get("payload") or {}).get("idempotency_key") == revert_key:
                    return {"status": "already_reverted", "event": event, "idempotency_key": revert_key}
            pushed = [
                e for e in self._pushed_events(task_id)
                if str((e.get("payload") or {}).get("commit") or "").lower().startswith(str(commit).lower())
            ]
            if not pushed:
                raise PushGateError("只能回滚已由 push gate 推送的提交")
            if not reason.strip():
                raise PushGateError("revert 必须提供 reason")
            resolved = self._resolve_commit(commit, root)
            dirty = _git_stdout(["status", "--porcelain"], root)
            if dirty:
                raise PushGateError("工作区存在未提交改动，禁止系统 revert")
            res = await asyncio.to_thread(
                self._run_git,
                ["-c", "user.name=AgentWorkbench", "-c", "user.email=agentworkbench@local",
                 "revert", "--no-edit", resolved],
                root, timeout=90.0,
            )
            if not res.ok:
                raise PushGateError(f"git revert 失败：{res.brief()}")
            new_commit = _git_stdout(["rev-parse", "HEAD"], root)
            if not new_commit:
                raise PushGateError("git revert 后无法解析新提交")
            stage_id = str((pushed[-1].get("payload") or {}).get("stage_id") or "")
            payload = {
                "stage_id": stage_id,
                "reverted_commit": resolved,
                "revert_commit": new_commit,
                "reason": reason.strip()[:1000],
                "idempotency_key": revert_key,
                "requires_gate": True,
                "reverted_at": utc_now(),
            }
            event = await self._append_event(task_id, "artifact.reverted", payload, event_id=revert_key)
            if self.planning is not None and stage_id:
                await self.planning.reopen_after_revert(
                    task_id, stage_id=stage_id, revert_commit=new_commit,
                    reverted_commit=resolved, reason=reason.strip()[:1000],
                )
            latest = self._events(task_id, ["artifact.reverted"])
            return {"status": "reverted", "event": latest[-1] if latest else event, "new_commit": new_commit,
                    "idempotency_key": revert_key}