"""状态迁移表（R1-2，初期只告警）。

**为什么只告警**：R1 的约束是「不改行为」。当前四条状态链散落在 worker / manager /
service 里，先建立一张可被引用的合法迁移表并让它只产出告警，才能在 R2 拆门面时
逐条对比真实迁移，而不是先改代码再猜哪些是合法路径。

用法::

    from agent_workbench.domain.state_machines import check_transition, warn_transition

    check_transition("turn", "running", "completed")   # -> None（合法）
    check_transition("turn", "completed", "running")   # -> "turn: completed -> running …"
    warn_transition("turn", "completed", "running", logger=log.warning)  # 只告警，不抛错

R2 起把返回值接进各自的状态写入口；R2 退出前仍需保持「告警不阻断」，直到所有
告警清零后再讨论是否升为硬约束。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final

#: 每个实体的合法迁移：``{"<from>": {"<to>", ...}}``。终态用空集合表示。
TRANSITIONS: Final[dict[str, dict[str, frozenset[str]]]] = {
    "session": {
        "idle": frozenset({"queued", "running", "tool", "paused", "failed", "ended"}),
        "queued": frozenset({"running", "idle", "failed", "ended"}),
        "running": frozenset({"tool", "idle", "paused", "failed", "ended"}),
        "tool": frozenset({"running", "idle", "paused", "failed", "ended"}),
        "paused": frozenset({"queued", "running", "idle", "failed", "ended"}),
        "failed": frozenset({"idle", "queued", "ended"}),
        "ended": frozenset({"idle"}),
    },
    "turn": {
        "queued": frozenset({"running", "cancelled", "failed"}),
        "running": frozenset({"completed", "failed", "interrupted", "cancelled"}),
        "completed": frozenset(),
        "failed": frozenset(),
        "interrupted": frozenset({"running", "cancelled"}),
        "cancelled": frozenset(),
    },
    "task": {
        "draft": frozenset({"queued", "running", "cancelled"}),
        "queued": frozenset({"running", "cancelled", "failed"}),
        "running": frozenset({"paused", "completed", "cancelled", "failed"}),
        "paused": frozenset({"queued", "running", "cancelled", "failed"}),
        "completed": frozenset(),
        "cancelled": frozenset(),
        "failed": frozenset({"queued", "running"}),
    },
    "delivery": {
        "queued": frozenset({"claimed", "failed"}),
        "claimed": frozenset({"running", "failed", "uncertain"}),
        "running": frozenset({"completed", "failed", "uncertain"}),
        "completed": frozenset(),
        "failed": frozenset({"queued"}),
        "uncertain": frozenset({"queued", "failed"}),
    },
    "collaboration": {
        "running": frozenset({"paused", "ended", "failed"}),
        "paused": frozenset({"running", "ended", "failed"}),
        "ended": frozenset(),
        "failed": frozenset(),
    },
}

ENTITIES: Final[frozenset[str]] = frozenset(TRANSITIONS)


def check_transition(entity: str, before: str | None, after: str) -> str | None:
    """返回 ``None`` 表示合法；否则返回人类可读的告警文本（**不抛异常**）。"""
    table = TRANSITIONS.get(entity)
    if table is None:
        return f"{entity}: 未登记的实体（before={before!r} after={after!r}）"
    if before is None:
        return None  # 创建路径没有前置状态
    if before == after:
        return None  # 幂等重写视为合法
    if before not in table:
        return f"{entity}: 未知的前置状态 {before!r}（after={after!r}）"
    if after not in table[before]:
        allowed = ", ".join(sorted(table[before])) or "（终态）"
        return f"{entity}: 非法迁移 {before} -> {after}，合法目标：{allowed}"
    return None


def warn_transition(
    entity: str,
    before: str | None,
    after: str,
    *,
    logger: Callable[[str], None] | None = None,
    context: str = "",
) -> str | None:
    """只在非法时调用 logger；永不抛错，永不阻断调用方。"""
    message = check_transition(entity, before, after)
    if message is None:
        return None
    text = f"[state-machine] {message}" + (f" ({context})" if context else "")
    if logger is not None:
        try:
            logger(text)
        except Exception:  # noqa: BLE001 - 告警本身不得成为故障源
            pass
    return text
