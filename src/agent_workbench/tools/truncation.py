"""工具输出硬上限与截断标记（P0-1）。

单个工具返回给模型的内容如果有硬上限，就不会出现「一次工具输出把整个
上下文窗口撑爆」。本模块只做纯文本裁剪，不改变业务语义：未超限时原样返回
（保持原始类型），超限时返回字符串并在尾部附上可识别的截断标记。

幂等语义（重要，R-01 钉死）：
* ``limit`` 约束的是**保留内容前缀长度**（字符）；截断标记是额外固定开销
  （约 100 字符，不计入 limit）。因此返回串长度可能略大于 limit。
* **同 cap 幂等**：把 cap_tool_output 的产物再传给相同或更大的 cap，原样返回
  同一个对象（不嵌套第二个标记）。
* **更小 cap 可继续收紧**：若后续层要求更小的 cap，会解析已有标记里的原始
  总量，把前缀再裁短并按原始总量重算省略数，**仍然只有一个标记**（不会嵌套），
  保证最终保留前缀 ≤ 新 cap。
* 三层顺序：registry（模型可见 cap = DEFAULT_MAX_TOOL_RESULT_CHARS）→
  adapter（同 cap，兜底）→ 落库（DEFAULT_MAX_TOOL_RESULT_STORE_CHARS，
  默认更大以保留审计原文）。任何一层 cap 变小都走「更小 cap 继续收紧」分支，
  不会出现「标记挡住裁剪导致漏截」。
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable

from agent_workbench.config import DEFAULT_MAX_TOOL_RESULT_CHARS

TRUNCATION_MARKER_PREFIX = "[输出已截断"
_MARKER_RE = re.compile(
    r"\[输出已截断：仅保留前 (\d+) 字符，省略 (\d+) 字符"
)


def _stringify(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001 - 无法序列化时退回 str()
        return str(value)


def _build_marker(kept_chars: int, omitted_chars: int) -> str:
    return (
        f"\n\n{TRUNCATION_MARKER_PREFIX}：仅保留前 {kept_chars} 字符，"
        f"省略 {omitted_chars} 字符。请缩小查询范围、分页或改用过滤条件重试。]"
    )


def _parse_marker(raw: str) -> tuple[str, int, int] | None:
    """解析尾部已有的截断标记。

    返回 ``(prefix, marker_start, original_total)``；没有可识别标记时返回 None。
    只认尾部 400 字符内的自有格式，避免用户内容里出现字样被误判。
    """
    window_start = max(0, len(raw) - 400)
    idx = raw.rfind(TRUNCATION_MARKER_PREFIX, window_start)
    if idx < 0:
        return None
    matched = _MARKER_RE.search(raw, idx)
    if matched is None:
        return None
    kept = int(matched.group(1))
    omitted = int(matched.group(2))
    prefix_end = idx
    if prefix_end >= 2 and raw[prefix_end - 2:prefix_end] == "\n\n":
        prefix_end -= 2
    prefix = raw[:prefix_end]
    original_total = max(kept + omitted, len(prefix) + omitted)
    return prefix, prefix_end, original_total


def cap_tool_output(
    value: Any,
    *,
    limit: int | None = None,
    on_truncate: Callable[[], None] | None = None,
) -> Any:
    """把工具输出的保留前缀限制在 ``limit`` 字符内；超限时追加截断标记。

    * ``limit`` 约束保留前缀长度，标记为额外固定开销（约 100 字符）；
    * ``value`` 是字符串且未超限 → 原样返回同一个字符串；
    * 非字符串且序列化后未超限 → 原样返回（保持工具声明的返回类型）；
    * 超限 → 返回截断后的字符串（含单个标记），并调用一次 ``on_truncate``；
    * 已有本模块标记且新 cap 不更小 → 原样返回（同 cap 幂等）；
    * 已有本模块标记且新 cap 更小 → 只收紧前缀并重写标记（不嵌套）。
    """
    cap = int(limit or DEFAULT_MAX_TOOL_RESULT_CHARS)
    cap = max(200, cap)
    raw = value if isinstance(value, str) else None
    if raw is None:
        rendered = _stringify(value)
        if len(rendered) <= cap:
            return value
        raw = rendered
    if len(raw) <= cap:
        return value
    existing = _parse_marker(raw)
    if existing is not None:
        prefix, _marker_start, original_total = existing
        if len(prefix) <= cap:
            # 同 cap（或更宽松 cap）幂等：内容已经是 ≤ cap 的前缀，不重复裁剪。
            return value
        kept_text = prefix[:cap]
        omitted = max(0, original_total - len(kept_text))
        if on_truncate is not None:
            on_truncate()
        return kept_text + _build_marker(len(kept_text), omitted)
    kept = raw[:cap]
    omitted = len(raw) - len(kept)
    if on_truncate is not None:
        on_truncate()
    return kept + _build_marker(len(kept), omitted)