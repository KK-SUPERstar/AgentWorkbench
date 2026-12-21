"""隔离测试环境（唯一权威入口）。

职责
----
1. **绝不触碰正式数据**：数据库、附件、日志、索引、工作区全部落在
   ``qa/.run/<label>`` 下，并通过 ``--data-dir`` / ``AGENT_WORKBENCH_DATA_DIR``
   显式覆盖；启动前断言目标目录不是用户真实数据目录。
2. **端口隔离**：后端与 Fake LLM 都使用系统分配的空闲端口，并写入 env.json。
3. **真实实现**：后端是生产 ``agent_workbench.api.server``，Runtime/Harness/
   工具/SQLite/WebSocket 全部真实；仅模型供应商指向 Fake LLM。
4. **可重复**：``up`` 幂等（已有健康实例则复用），``down`` 精确按 pid 关闭。

CLI::

    python -m harness.env up     [--label qa] [--web-dist]
    python -m harness.env status [--label qa]
    python -m harness.env down   [--label qa]
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

QA_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = QA_ROOT.parent
SRC_ROOT = REPO_ROOT / "src"
VENV_PYTHON = QA_ROOT / ".venv" / "Scripts" / "python.exe"

TOKEN_PREFIX = "qa-local-token"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _http_json(url: str, *, token: str | None = None, timeout: float = 5.0) -> dict[str, Any] | None:
    request = urllib.request.Request(url)
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None


def _wait(predicate, timeout: float, interval: float = 0.4) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


@dataclass
class QaEnv:
    label: str = "qa"
    web_dist: str | None = None

    def __post_init__(self) -> None:
        self.run_dir = QA_ROOT / ".run" / self.label
        self.data_root = self.run_dir / "data-root"
        self.workspaces = self.run_dir / "workspaces"
        self.logs = self.run_dir / "logs"
        self.evidence = self.run_dir / "evidence"
        self.env_file = self.run_dir / "env.json"
        self.token = f"{TOKEN_PREFIX}-{self.label}"
        self.fake_port = 0
        self.backend_port = 0
        self._fake_proc: subprocess.Popen | None = None
        self._backend_proc: subprocess.Popen | None = None

    # ------------------------------------------------------------------ setup
    def prepare_dirs(self) -> None:
        for path in (self.data_root, self.workspaces, self.logs, self.evidence):
            path.mkdir(parents=True, exist_ok=True)
        # 隔离断言：目标必须位于 qa/.run 下，且不得等于真实数据目录。
        resolved = self.data_root.resolve()
        resolved.relative_to((QA_ROOT / ".run").resolve())
        real = (Path(os.environ.get("LOCALAPPDATA", Path.home())) / "AgentWorkbench").resolve()
        if str(resolved).lower().startswith(str(real).lower()):
            raise RuntimeError(f"拒绝在正式数据目录上运行测试：{resolved}")

    def _child_env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(SRC_ROOT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        env["PYTHONIOENCODING"] = "utf-8"
        env["AGENT_WORKBENCH_DATA_DIR"] = str(self.data_root)
        # 避免测试进程继承真实环境里的模型/端口配置。
        for key in ("AGENT_WORKBENCH_API_TOKEN", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
            env.pop(key, None)
        return env

    def start_fake_llm(self) -> int:
        if self._alive_fake():
            return self.fake_port
        self.fake_port = _free_port()
        stdout = open(self.logs / "fake_llm.out.log", "ab", buffering=0)
        self._fake_proc = subprocess.Popen(
            [str(VENV_PYTHON), str(QA_ROOT / "fake_llm" / "server.py"), str(self.fake_port)],
            cwd=str(REPO_ROOT), env=self._child_env(),
            stdout=stdout, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        ok = _wait(lambda: _http_json(f"http://127.0.0.1:{self.fake_port}/__control/health") is not None, 40)
        if not ok:
            raise RuntimeError(f"Fake LLM 未在 40s 内就绪，见 {self.logs / 'fake_llm.out.log'}")
        return self.fake_port

    def _alive_fake(self) -> bool:
        if not self.fake_port:
            return False
        return _http_json(f"http://127.0.0.1:{self.fake_port}/__control/health", timeout=2) is not None

    def start_backend(self) -> int:
        if self.health_ok():
            return self.backend_port
        self.backend_port = _free_port()
        handshake = self.run_dir / "backend.json"
        handshake.unlink(missing_ok=True)
        args = [
            str(VENV_PYTHON), "-m", "agent_workbench.api.server",
            "--port", str(self.backend_port),
            "--token", self.token,
            "--data-dir", str(self.data_root),
            "--handshake", str(handshake),
            "--log-dir", str(self.logs),
            "--log-level", "warning",
        ]
        if self.web_dist:
            args += ["--web-dist", str(Path(self.web_dist).resolve())]
        stdout = open(self.logs / "backend.out.log", "ab", buffering=0)
        self._backend_proc = subprocess.Popen(
            args, cwd=str(REPO_ROOT), env=self._child_env(),
            stdout=stdout, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        ok = _wait(self.health_ok, 120, 0.5)
        if not ok:
            raise RuntimeError(
                f"后端未在 120s 内就绪（port={self.backend_port}），见 {self.logs / 'backend.out.log'}"
            )
        return self.backend_port

    def health_ok(self) -> bool:
        if not self.backend_port:
            return False
        data = _http_json(
            f"http://127.0.0.1:{self.backend_port}/system/health",
            token=self.token, timeout=3,
        )
        return bool(data and data.get("ok", True))

    # ------------------------------------------------------------------- URL
    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.backend_port}"

    @property
    def model_base_url(self) -> str:
        return f"http://127.0.0.1:{self.fake_port}/v1"

    # ---------------------------------------------------------------- persist
    def write_env(self) -> dict[str, Any]:
        payload = {
            "label": self.label,
            "base_url": self.base_url,
            "token": self.token,
            "fake_llm_url": self.model_base_url,
            "fake_llm_control": f"http://127.0.0.1:{self.fake_port}",
            "data_root": str(self.data_root),
            "workspaces": str(self.workspaces),
            "evidence": str(self.evidence),
            "web_dist": self.web_dist,
            "pids": {
                "backend": self._backend_proc.pid if self._backend_proc and self._backend_proc.poll() is None else None,
                "fake_llm": self._fake_proc.pid if self._fake_proc and self._fake_proc.poll() is None else None,
            },
            "started_at": time.time(),
        }
        self.env_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return payload

    # ------------------------------------------------------------------ stop
    def stop(self) -> None:
        if self._backend_proc and self._backend_proc.poll() is None:
            try:
                req = urllib.request.Request(
                    f"{self.base_url}/system/shutdown", method="POST",
                    headers={"Authorization": f"Bearer {self.token}"},
                )
                urllib.request.urlopen(req, timeout=5).read()
            except Exception:  # noqa: BLE001
                pass
            try:
                self._backend_proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self._backend_proc.kill()
        if self._fake_proc and self._fake_proc.poll() is None:
            self._fake_proc.kill()
        for pid_key in ("backend", "fake_llm"):
            pass

    # ------------------------------------------------------------------- seed
    def client(self):
        from harness.api import Api
        return Api(self.base_url, self.token)

    def seed_core(self, *, name: str = "QA") -> dict[str, Any]:
        """建立测试模型配置 + Agent + 会话 + 工作区（全部指向隔离资源）。"""
        api = self.client()
        workspace = self.workspaces / f"{name.lower()}-{int(time.time() * 1000) % 100000}"
        workspace.mkdir(parents=True, exist_ok=True)
        (workspace / "README.md").write_text("# QA fixture\n", encoding="utf-8")
        (workspace / "src").mkdir(exist_ok=True)
        (workspace / "src" / "app.py").write_text(
            "def add(a, b):\n    return a + b\n\n\ndef main():\n    return add(1, 2)\n",
            encoding="utf-8",
        )
        model = api.post("/models", {
            "display_name": f"{name} fake model",
            "provider": "custom",
            "base_url": self.model_base_url,
            "model_id": "fake-stream",
            "api_key": "qa-key",
            "timeout_s": 30,
            "max_output": 4096,
            "params": {"temperature": 0},
            "enabled": True,
        })
        agent = api.post("/agents", {
            "name": f"{name} agent",
            "model_config_id": model["id"],
            "role": "worker",
            "system_prompt": "QA agent",
            "permissions": {"read": True, "write": True, "terminal": True},
        })
        session = api.post("/sessions", {
            "name": f"{name} session",
            "model_config_id": model["id"],
            "agent_id": agent["id"],
            "workspace_path": str(workspace),
            "permissions": {"read": True, "write": True, "terminal": True},
            "context_kind": "direct",
        })
        return {
            "model": model, "agent": agent, "session": session,
            "workspace": str(workspace),
        }


def load_env(label: str = "qa") -> dict[str, Any]:
    path = QA_ROOT / ".run" / label / "env.json"
    if not path.is_file():
        raise SystemExit(f"未找到 {path}，先运行 python -m harness.env up --label {label}")
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="harness.env")
    parser.add_argument("action", choices=["up", "down", "status"])
    parser.add_argument("--label", default="qa")
    parser.add_argument("--web-dist", default="")
    args = parser.parse_args(argv)

    if args.action == "status":
        try:
            env = load_env(args.label)
        except SystemExit as exc:
            print(exc)
            return 1
        health = _http_json(env["base_url"] + "/system/health", token=env["token"])
        print(json.dumps({"env": env, "health": health}, ensure_ascii=False, indent=2))
        return 0 if health else 1

    if args.action == "down":
        try:
            env = load_env(args.label)
        except SystemExit as exc:
            print(exc)
            return 0
        for key in ("backend", "fake_llm"):
            pid = (env.get("pids") or {}).get(key)
            if not pid:
                continue
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True, check=False)
        print("stopped")
        return 0

    qa = QaEnv(label=args.label, web_dist=args.web_dist or None)
    qa.prepare_dirs()
    qa.start_fake_llm()
    qa.start_backend()
    print(json.dumps(qa.write_env(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
