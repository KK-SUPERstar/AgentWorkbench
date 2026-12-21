"""Schemathesis 契约扫描：只读全量 + 写操作白名单两次扫描。

为什么分两次：
1. 只读 GET 可以放心全量 fuzz，任何 5xx 都是真缺陷；
2. 写操作必须排除会关机、真打外网、动真实凭证的端点，
   否则"测试"本身就会把环境或外部账号搞坏。

Schemathesis 4.35 没有 --hook，响应体契约（错误信封）由本脚本后置校验。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx

QA = Path(__file__).resolve().parent.parent
VENV_SCRIPTS = QA / ".venv" / "Scripts"
OUT = QA / "reports" / "schemathesis"

# 危险端点：关机 / 崩溃注入 / 真打外网 / 真实账号登录 / 真实凭证扫描
EXCLUDE_PREFIXES = (
    "/system/shutdown",
    "/system/crash",
    "/codex/accounts/login",
    "/models/probe",
    "/web-accounts",
)


def load_env(label: str) -> dict[str, Any]:
    path = QA / ".run" / label / "env.json"
    if not path.exists():
        raise SystemExit(f"缺少运行环境 {path}，先执行 python -m harness.env up --label {label}")
    return json.loads(path.read_text(encoding="utf-8"))


def fetch_spec(env: dict[str, Any]) -> dict[str, Any]:
    with httpx.Client(
        base_url=env["base_url"],
        headers={"Authorization": f"Bearer {env['token']}"},
        timeout=60,
    ) as client:
        response = client.get("/openapi.json")
        response.raise_for_status()
        return response.json()


def split_spec(spec: dict[str, Any]) -> tuple[dict, dict, list[str]]:
    """返回（只读 spec，写 spec，被排除的端点）。"""
    read_paths: dict[str, Any] = {}
    write_paths: dict[str, Any] = {}
    excluded: list[str] = []
    for path, operations in spec["paths"].items():
        if any(path.startswith(prefix) for prefix in EXCLUDE_PREFIXES):
            excluded.append(path)
            continue
        get_ops = {m: o for m, o in operations.items() if m == "get"}
        other_ops = {m: o for m, o in operations.items() if m != "get"}
        if get_ops:
            read_paths[path] = get_ops
        if other_ops:
            write_paths[path] = other_ops
    read = {**spec, "paths": read_paths}
    write = {**spec, "paths": write_paths}
    return read, write, excluded


def run_schemathesis(
    schema_path: Path, env: dict[str, Any], name: str, max_examples: int,
) -> dict[str, Any]:
    report_dir = OUT / name
    report_dir.mkdir(parents=True, exist_ok=True)
    command = [
        str(VENV_SCRIPTS / "schemathesis.exe"),
        "run", str(schema_path),
        "-u", env["base_url"],
        "-H", f"Authorization: Bearer {env['token']}",
        "-c", "all",
        "--phases", "coverage,fuzzing",
        "-n", str(max_examples),
        "--request-timeout", "20",
        "--max-response-time", "25",
        "--report", "junit,json,html",
        "--report-dir", str(report_dir),
        "--report-junit-path", str(report_dir / "junit.xml"),
        "--report-json-path", str(report_dir / "report.json"),
        "--report-html-path", str(report_dir / "html"),
    ]
    completed = subprocess.run(
        command, cwd=str(QA), capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    (report_dir / "cli.log").write_text(
        f"$ {' '.join(command)}\n\n[stdout]\n{completed.stdout}\n\n[stderr]\n{completed.stderr}",
        encoding="utf-8",
    )
    failures = collect_failures(report_dir)
    return {
        "phase": name,
        "exit_code": completed.returncode,
        "report_dir": str(report_dir),
        "failure_count": len(failures),
        "failures": failures[:50],
        "cli_tail": (completed.stdout or completed.stderr or "")[-1500:],
    }


def collect_failures(report_dir: Path) -> list[dict[str, Any]]:
    """Schemathesis 4.35 的 JSON 报告把同名失败聚合在 ``failures`` 里。

    结构：``[{type, code, title, severity, count, operations: [...]}]``。
    """
    path = report_dir / "report.json"
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    rows: list[dict[str, Any]] = []
    for failure in data.get("failures") or []:
        operations = failure.get("operations") or []
        rows.append({
            "code": failure.get("code"),
            "title": failure.get("title"),
            "severity": failure.get("severity"),
            "count": failure.get("count"),
            "operations": operations,
        })
    for error in data.get("errors") or []:
        rows.append({"code": "ERROR", "title": str(error)[:300], "severity": "error",
                     "count": 1, "operations": []})
    return rows


def envelope_probe(env: dict[str, Any]) -> dict[str, Any]:
    """错误信封契约：4xx/5xx 必须给出可读定位信息（code/message/trace_id 或 detail）。"""
    probes = [
        ("POST", "/agents", {}),
        ("POST", "/sessions", {}),
        ("POST", "/models", {"display_name": "x"}),
        ("GET", "/sessions/sess_does_not_exist", None),
        ("GET", "/tasks/task_does_not_exist", None),
    ]
    results: list[dict[str, Any]] = []
    with httpx.Client(
        base_url=env["base_url"],
        headers={"Authorization": f"Bearer {env['token']}"},
        timeout=30,
    ) as client:
        for method, path, payload in probes:
            response = client.request(method, path, json=payload)
            body: Any
            try:
                body = response.json()
            except Exception:  # noqa: BLE001
                body = {"raw": response.text[:200]}
            shaped = (
                isinstance(body, dict)
                and (
                    {"code", "message"} <= set((body.get("error") or {}))
                    or "detail" in body
                )
            )
            results.append({
                "method": method, "path": path, "status": response.status_code,
                "enveloped": bool(shaped), "body": body,
            })
    return {
        "probes": results,
        "all_enveloped": all(r["enveloped"] and 400 <= r["status"] < 500 for r in results),
    }


def main() -> int:
    label = sys.argv[1] if len(sys.argv) > 1 else "dev"
    max_examples = int(sys.argv[2]) if len(sys.argv) > 2 else 15
    env = load_env(label)
    OUT.mkdir(parents=True, exist_ok=True)
    spec = fetch_spec(env)
    read, write, excluded = split_spec(spec)
    read_path = OUT / "openapi.read.json"
    write_path = OUT / "openapi.write.json"
    read_path.write_text(json.dumps(read, ensure_ascii=False, indent=2), encoding="utf-8")
    write_path.write_text(json.dumps(write, ensure_ascii=False, indent=2), encoding="utf-8")

    summary: dict[str, Any] = {
        "label": label,
        "base_url": env["base_url"],
        "max_examples": max_examples,
        "paths_total": len(spec["paths"]),
        "paths_read": len(read["paths"]),
        "paths_write": len(write["paths"]),
        "paths_excluded": excluded,
        "phases": [],
        "envelope": envelope_probe(env),
    }
    summary["phases"].append(run_schemathesis(read_path, env, "read", max_examples))
    summary["phases"].append(run_schemathesis(write_path, env, "write", max_examples))
    summary["failure_total"] = sum(p["failure_count"] for p in summary["phases"])

    (OUT / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8",
    )
    print(json.dumps({
        "paths": summary["paths_total"],
        "read": summary["paths_read"],
        "write": summary["paths_write"],
        "excluded": excluded,
        "failures": summary["failure_total"],
        "envelope_ok": summary["envelope"]["all_enveloped"],
        "report": str(OUT / "summary.json"),
    }, ensure_ascii=False, indent=2))
    return 0 if summary["failure_total"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
