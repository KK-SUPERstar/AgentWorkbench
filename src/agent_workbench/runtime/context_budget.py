"""静态注入的上下文窗口预算（P0-3）。

历史消息已经由官方 ``TieredCompaction`` 按 ``model_config.context_limit``
压缩；但每轮都会重新注入、且不经过 compaction 的静态块（记忆背景等）
此前没有按窗口预算裁剪。本模块按模型上下文窗口为静态注入分配配额，
超限时保留头部并追加可识别标记，结果同时返回审计字段。

单位口径（R-03 钉死）：
* ``context_limit`` 是 token 数，因此预算**统一按估算 token 判定**，不再用
  「字符数 ≤ 预算字符数」这种中英不对称的比较。
* ``estimate_tokens`` 是保守系数：CJK 字符 ≈ 1 token/字，其余字符 ≈ 4 字符/token。
* ``MEMORY_BUDGET_FRACTION = 0.25`` 只作用于**整个记忆背景块**（项目 + 任务 +
  会话三层在 ``memory_context`` 里合并后的一个块），不是每层各 25%；
  系统提示 / 群组意图 / 本轮 ask / 工具结果不在这 25% 内（另有各自的硬上限与
  TieredCompaction 负责历史压缩）。

双口径边界（2026-12-22 复核钉死）：
* 正常口径：25% 记忆背景 + 12.5% pinned facts = 37.5% 静态预算上限。
* **1000 窗口下 37.5% 约束让位于 R-03 绝对下限 500**：``memory_budget_tokens(1000)``
  返回 500（而不是 250），``pinned_budget_tokens(1000, 1000)`` 返回 125，合计
  625 > 1000×37.5%=375。这是既定策略而非漏 clamp——R-03 的 500 token 硬下限优先于
  比例分片；``ContextManager`` 自身又把有效窗口钳到 ``max(8000, context_limit)``，
  实际运行时不会触发 1000 窗口分支。测试
  ``test_static_budget_375_percent_boundary_and_documented_small_window_floor``
  同时断言该边界与本说明存在。
* pinned tool_states 容量 trade-off：uncertain 独立上限 24 条，denied/error 共享 12 条；
  超过上限时同组较老的 uncertain 会被省略（``tool_states_uncertain_omitted`` 记录数量，
  渲染标题也会提示人工核查），避免大量 denied/error 挤占 uncertain。
"""

from __future__ import annotations

from dataclasses import dataclass

# 保守估算：CJK 字符约 1 token/字，其余字符约 4 字符/token。
MEMORY_BUDGET_FRACTION = 0.25
MIN_MEMORY_BUDGET_TOKENS = 500
MAX_MEMORY_BUDGET_TOKENS = 24_000
# 静态注入的第二个独立切片：pinned facts 最多占窗口 12.5%，且不超过显式配置值。
# 静态注入总上限 = 25% 记忆背景 + 12.5% pinned facts = 37.5%，其余 >=62.5% 留给
# 系统提示、历史消息（压缩后）、当前 ask 与工具输出；不改变 R-03 的记忆预算口径。
PINNED_FACTS_BUDGET_FRACTION = 0.125
MIN_PINNED_BUDGET_TOKENS = 100


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    cjk = sum(1 for ch in text if ord(ch) >= 0x2E80)
    other = len(text) - cjk
    return cjk + (other + 3) // 4


def memory_budget_tokens(context_limit: int) -> int:
    """按上下文窗口计算整个记忆背景块的 token 配额（25%，上下限夹紧）。"""
    window = max(1_000, int(context_limit or 0))
    return min(
        MAX_MEMORY_BUDGET_TOKENS,
        max(MIN_MEMORY_BUDGET_TOKENS, int(window * MEMORY_BUDGET_FRACTION)),
    )


def pinned_budget_tokens(configured: int, context_limit: int) -> int:
    """pinned facts 的生效 token 预算：显式配置与窗口 12.5% 取小。"""
    cap = max(
        MIN_PINNED_BUDGET_TOKENS,
        int(max(1_000, int(context_limit or 0)) * PINNED_FACTS_BUDGET_FRACTION),
    )
    return max(MIN_PINNED_BUDGET_TOKENS, min(int(configured or 0), cap))


def memory_budget_chars(context_limit: int) -> tuple[int, int]:
    """兼容旧调用名：返回 ``(保守字符参考上限, token 预算)``。

    保守参考上限 = token 预算（CJK 1 字符 ≈ 1 token 时最保守的字符数）；
    实际裁剪一律由 :func:`estimate_tokens` 判定，不依赖该字符数。
    """
    tokens = memory_budget_tokens(context_limit)
    return tokens, tokens


@dataclass(frozen=True)
class InjectedBudgetResult:
    text: str
    original_chars: int
    kept_chars: int
    truncated: bool
    estimated_tokens: int
    budget_tokens: int
    budget_chars: int
    context_limit: int

    def audit(self) -> dict[str, int | bool | str]:
        return {
            "original_chars": self.original_chars,
            "kept_chars": self.kept_chars,
            "truncated": self.truncated,
            "estimated_tokens": self.estimated_tokens,
            "budget_tokens": self.budget_tokens,
            # 兼容字段：token 预算对应的保守字符参考上限（非裁剪判据）。
            "budget_chars": self.budget_chars,
            "context_limit": self.context_limit,
            "unit": "token_estimate",
        }


def _trim_marker(original_chars: int, kept_chars: int, omitted_chars: int) -> str:
    return (
        f"\n…[静态注入已按上下文预算截断：原 {original_chars} 字符，保留 {kept_chars} 字符，"
        f"省略 {omitted_chars} 字符]"
    )


def trim_injected_context(text: str, *, context_limit: int) -> InjectedBudgetResult:
    """按模型上下文窗口裁剪静态注入文本（主要给记忆背景用）。

    裁剪判据是估算 token 数：保留头部前缀，二分查找「前缀 + 截断标记」仍不超过
    token 预算的最大前缀长度；中英混排分别按各自系数估算，不再按字符一刀切。
    """
    raw = str(text or "")
    token_budget = memory_budget_tokens(context_limit)
    window = max(1_000, int(context_limit or 0))
    estimate = estimate_tokens(raw)
    if estimate <= token_budget:
        return InjectedBudgetResult(
            text=raw,
            original_chars=len(raw),
            kept_chars=len(raw),
            truncated=False,
            estimated_tokens=estimate,
            budget_tokens=token_budget,
            budget_chars=token_budget,
            context_limit=window,
        )

    def render(kept_len: int) -> str:
        omitted = len(raw) - kept_len
        return raw[:kept_len] + _trim_marker(len(raw), kept_len, omitted)

    low, high = 0, len(raw) - 1
    best = 0
    while low <= high:
        mid = (low + high) // 2
        if estimate_tokens(render(mid)) <= token_budget:
            best = mid
            low = mid + 1
        else:
            high = mid - 1
    trimmed = render(best)
    return InjectedBudgetResult(
        text=trimmed,
        original_chars=len(raw),
        kept_chars=best,
        truncated=True,
        estimated_tokens=estimate_tokens(trimmed),
        budget_tokens=token_budget,
        budget_chars=token_budget,
        context_limit=window,
    )