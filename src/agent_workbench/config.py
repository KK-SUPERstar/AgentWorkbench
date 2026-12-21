from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "AgentWorkbench"
APP_VERSION = "0.1.0"
ORG_NAME = "AgentWorkbench"

# Allow tests and portable runs to redirect all runtime state.
_DATA_DIR_ENV = "AGENT_WORKBENCH_DATA_DIR"


def app_data_dir() -> Path:
    override = os.environ.get(_DATA_DIR_ENV)
    if override:
        return Path(override).expanduser().resolve()
    local = os.environ.get("LOCALAPPDATA")
    base = Path(local) if local else Path.home() / "AppData" / "Local"
    return base / APP_NAME


def data_dir() -> Path:
    return app_data_dir() / "data"


def attachments_dir() -> Path:
    return data_dir() / "attachments"


def logs_dir() -> Path:
    return app_data_dir() / "logs"


def memory_dir() -> Path:
    return data_dir() / "memory"


def index_dir() -> Path:
    """Root for code-index databases.

    Deliberately outside the project workspace: an index is derived state and
    must never appear in the user's repository or in git.
    """
    return data_dir() / "index"


def db_path() -> Path:
    return data_dir() / "workbench.db"


def conversations_db_path() -> Path:
    return data_dir() / "conversations.db"


def ensure_dirs() -> None:
    for path in (data_dir(), attachments_dir(), logs_dir(), memory_dir()):
        path.mkdir(parents=True, exist_ok=True)


DEFAULT_MAX_CONCURRENT_INFERENCE = 2
DEFAULT_MAX_PARALLEL_TOOLS = int(os.environ.get("AGENT_WORKBENCH_MAX_PARALLEL_TOOLS", "4"))
DEFAULT_TOOL_TIMEOUT = 60.0
DEFAULT_INDEX_MAX_FILES = 20_000
DEFAULT_INDEX_MAX_FILE_BYTES = 512_000
DEFAULT_INDEX_REFRESH_SECONDS = 2.0
# Read-ledger rows kept per session; older windows are pruned so a long-lived
# session cannot grow the index database without bound.
DEFAULT_INDEX_MAX_READ_ROWS = 50_000
DEFAULT_MAX_DELIVERIES = 20
DEFAULT_COMMAND_TIMEOUT = 120
DEFAULT_MAX_TOOL_OUTPUT_CHARS = 20_000
# P0-1：单次工具输出返回给模型的硬上限（字符）；超出部分截断并附截断标记。
DEFAULT_MAX_TOOL_RESULT_CHARS = max(
    1_000, int(os.environ.get("AGENT_WORKBENCH_MAX_TOOL_RESULT_CHARS", str(DEFAULT_MAX_TOOL_OUTPUT_CHARS)))
)
# 工具结果落库（tool_calls.result_text 等）的硬上限，避免把完整大输出重复写库。
DEFAULT_MAX_TOOL_RESULT_STORE_CHARS = max(
    4_000, int(os.environ.get("AGENT_WORKBENCH_MAX_TOOL_RESULT_STORE_CHARS", "64000"))
)
DEFAULT_MAX_READ_CHARS = 20_000
DEFAULT_CONTEXT_LIMIT = 128_000
DEFAULT_MAX_OUTPUT = 8_192
DEFAULT_MODEL_TIMEOUT = 180.0
DEFAULT_IDLE_SCAN_INTERVAL = float(os.environ.get("AGENT_WORKBENCH_IDLE_SCAN_SECONDS", "180"))
# D-2：意图信号暂停后的超时提醒阈值（秒）；0 表示不提醒（默认行为始终是等待人工）。
DEFAULT_PAUSE_TIMEOUT_SECONDS = max(
    0.0, float(os.environ.get("AGENT_WORKBENCH_PAUSE_TIMEOUT_SECONDS", "600"))
)


def resource_path(relative: str) -> Path:
    """Resolve a bundled resource both in source and PyInstaller onedir."""
    base = getattr(sys, "_MEIPASS", None)
    root = Path(base) if base else Path(__file__).resolve().parents[2]
    return root / relative
