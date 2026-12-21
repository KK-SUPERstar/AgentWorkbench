"""Runtime 优化 P0 回归（2026-12-21 文档《Runtime 优化空间与工具缺口》）。

覆盖四项与发布基线绑定的 P0：

1. 工具输出大小硬上限 + 截断标记（registry / 截断工具幂等）；
2. /system/metrics 运行时关键指标（队列 / semaphore / 投递积压 / watchdog）；
3. 静态注入（记忆背景）按 context_limit 的窗口预算裁剪；
4. D-08 模型配置语义校验（model_id / base_url，路由占位模型豁免）。
"""

from __future__ import annotations

import asyncio

import pytest

from agent_workbench.api.routers.system import metrics as system_metrics_route
from agent_workbench.application.service import AppService
from agent_workbench.config import DEFAULT_MAX_TOOL_RESULT_CHARS
from agent_workbench.domain.entities import ModelConfig
from agent_workbench.runtime.context_budget import (
    estimate_tokens,
    memory_budget_chars,
    memory_budget_tokens,
    trim_injected_context,
)
from agent_workbench.runtime.metrics import InstrumentedSemaphore, RuntimeMetrics, semaphore_summary
from agent_workbench.tools.registry import ToolSpec, tool_metrics_snapshot
from agent_workbench.tools.truncation import TRUNCATION_MARKER_PREFIX, cap_tool_output


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WORKBENCH_DATA_DIR", str(tmp_path / "data"))
    return AppService.create()


# ---------------------------------------------------------------- P0-1 工具输出硬上限


def test_cap_tool_output_truncates_with_marker_and_is_idempotent():
    huge = "x" * (DEFAULT_MAX_TOOL_RESULT_CHARS + 5_000)
    capped = cap_tool_output(huge)
    assert isinstance(capped, str)
    assert capped.startswith("x" * 200)
    assert TRUNCATION_MARKER_PREFIX in capped[-240:]
    assert "省略 5000 字符" in capped
    assert len(capped) < len(huge)
    # 幂等：带标记的文本再次经过 cap 不再重复裁剪。
    assert cap_tool_output(capped) is capped


def test_cap_tool_output_tighter_cap_does_not_nest_markers():
    huge = "x" * 1_500
    first = cap_tool_output(huge, limit=800)
    assert isinstance(first, str)
    assert first.startswith("x" * 800)
    assert first.count(TRUNCATION_MARKER_PREFIX) == 1
    assert "省略 700 字符" in first
    # 同 cap / 更宽松 cap：原样返回（同对象），不二次裁剪。
    assert cap_tool_output(first, limit=800) is first
    assert cap_tool_output(first, limit=2_000) is first
    # 更小 cap：解析已有标记，只收紧前缀并重写标记（仍只有一个标记）。
    tighter = cap_tool_output(first, limit=400)
    assert isinstance(tighter, str)
    assert tighter.startswith("x" * 400)
    assert tighter.count(TRUNCATION_MARKER_PREFIX) == 1
    assert "省略 1100 字符" in tighter
    assert cap_tool_output(tighter, limit=400) is tighter


def test_cap_tool_output_keeps_small_values_and_types():
    assert cap_tool_output("small") == "small"
    payload = {"status": "success", "items": [1, 2, 3]}
    assert cap_tool_output(payload) is payload
    # 非字符串超限时序列化后截断，并带标记。
    big_list = {"items": ["y" * 1_000 for _ in range(40)]}
    capped = cap_tool_output(big_list)
    assert isinstance(capped, str)
    assert TRUNCATION_MARKER_PREFIX in capped[-240:]


def test_registry_wrapper_caps_tool_output_and_counts(monkeypatch):
    monkeypatch.setattr(
        "agent_workbench.tools.truncation.DEFAULT_MAX_TOOL_RESULT_CHARS", 400
    )

    async def huge_tool() -> str:
        return '{"status":"success","data":"' + ("z" * 1_200) + '"}'

    spec = ToolSpec(name="huge_test_tool", func=huge_tool, parallel_safe=False)
    wrapped = spec.build_callable()
    before = tool_metrics_snapshot()["output"]["capped_total"]
    result = asyncio.run(wrapped())
    assert TRUNCATION_MARKER_PREFIX in result[-240:]
    assert len(result) < 1_200
    after = tool_metrics_snapshot()["output"]["capped_total"]
    assert after == before + 1


def test_registry_wrapper_caps_sync_tool_output(monkeypatch):
    monkeypatch.setattr(
        "agent_workbench.tools.truncation.DEFAULT_MAX_TOOL_RESULT_CHARS", 300
    )

    def sync_tool() -> str:
        return "s" * 800

    wrapped = ToolSpec(name="sync_huge_tool", func=sync_tool, parallel_safe=False).build_callable()
    result = wrapped()
    assert TRUNCATION_MARKER_PREFIX in result[-240:]
    assert len(result) < 800


# ---------------------------------------------------------------- P0-2 运行时指标


def test_instrumented_semaphore_tracks_waiters():
    async def scenario():
        metrics = RuntimeMetrics()
        sem = InstrumentedSemaphore(1, metrics, "inference")
        order: list[str] = []

        async def second():
            async with sem:
                order.append("second")

        async with sem:
            order.append("first")
            task = asyncio.create_task(second())
            await asyncio.sleep(0.02)
            mid = semaphore_summary(metrics, "inference")
            assert mid["in_use"] == 1
            assert mid["waiting"] == 1
        await task
        return metrics, order

    metrics, order = asyncio.run(scenario())
    summary = semaphore_summary(metrics, "inference")
    assert order == ["first", "second"]
    assert summary["limit"] == 1
    assert summary["in_use"] == 0
    assert summary["waiting"] == 0
    assert summary["acquired_total"] == 2
    assert summary["waited_total"] >= 1
    assert summary["wait_ms"]["count"] == 2


def test_runtime_metrics_snapshot_contract(service):
    snapshot = service.runtime.metrics_snapshot()
    assert snapshot["available"] is True
    assert set(snapshot["queues"]) >= {"workers", "busy_workers", "queue_depth", "pending_by_session"}
    assert set(snapshot["inference_semaphore"]) >= {
        "limit", "in_use", "waiting", "acquired_total", "waited_total", "wait_ms",
    }
    assert snapshot["inference_semaphore"]["limit"] >= 1
    deliveries = snapshot["deliveries"]
    assert deliveries["backlog"] == deliveries["queued"] + deliveries["claimed"] + deliveries["running"]
    assert set(snapshot["watchdog"]) >= {
        "scans_total", "compensated_sessions_total", "last_woken_sessions", "last_run_at",
    }
    assert "tool_semaphore" in snapshot and "tool_output" in snapshot
    assert "context_budget" in snapshot


def test_system_metrics_endpoint_delegates_to_runtime(service):
    class _State:
        pass

    state = _State()
    state.service = service
    payload = asyncio.run(system_metrics_route(state))
    assert payload["available"] is True
    assert "queues" in payload and "deliveries" in payload


def test_system_metrics_endpoint_without_runtime():
    class _State:
        service = type("S", (), {"runtime": None})()

    payload = asyncio.run(system_metrics_route(_State()))
    assert payload["available"] is False
    assert "tool_metrics" in payload


# ---------------------------------------------------------------- P0-3 静态注入预算


def test_static_injection_trimmed_by_context_window():
    text = "记忆" * 6_000  # 12_000 字符 ≈ 12_000 tokens
    result = trim_injected_context(text, context_limit=8_000)
    assert result.truncated is True
    assert result.budget_tokens == 2_000  # 8k 窗口 × 25%
    assert 0 < result.kept_chars < 2_000
    assert result.text.startswith("记忆")
    assert "静态注入已按上下文预算截断" in result.text
    # 裁剪判据是 token 预算：含标记的估算 token 不超过预算。
    assert result.estimated_tokens <= result.budget_tokens
    assert result.audit()["truncated"] is True
    assert result.audit()["unit"] == "token_estimate"


def test_static_budget_uses_token_estimator_not_char_count():
    # 8k 窗口 → 2_000 token 预算：CJK 约 1 token/字，ASCII 约 4 字符/token。
    assert estimate_tokens("记" * 1_500) <= 2_000
    assert estimate_tokens("a" * 7_900) <= 2_000
    # 中英各自在预算内时都不应被裁剪（不再按统一字符数一刀切）。
    assert trim_injected_context("记" * 1_500, context_limit=8_000).truncated is False
    assert trim_injected_context("a" * 7_900, context_limit=8_000).truncated is False
    # 各自超预算时都按 token 裁到预算内，ASCII 保留字符数约为 CJK 的 4 倍。
    zh_big = trim_injected_context("记" * 2_500, context_limit=8_000)
    en_big = trim_injected_context("a" * 9_000, context_limit=8_000)
    assert zh_big.truncated and zh_big.estimated_tokens <= 2_000
    assert en_big.truncated and en_big.estimated_tokens <= 2_000
    assert en_big.kept_chars > zh_big.kept_chars * 2


def test_static_injection_within_budget_untouched():
    result = trim_injected_context("短记忆背景", context_limit=128_000)
    assert result.truncated is False
    assert result.text == "短记忆背景"
    assert result.original_chars == result.kept_chars


def test_memory_budget_tokens_bounds():
    assert memory_budget_tokens(1_000) == 500  # 下限
    assert memory_budget_tokens(8_000) == 2_000  # 25%
    assert memory_budget_tokens(128_000) == 24_000  # 上限
    assert memory_budget_tokens(1_000_000) == 24_000  # 上限
    chars_low, tokens_low = memory_budget_chars(1_000)
    assert chars_low == tokens_low == 500


# ---------------------------------------------------------------- P0-4 D-08 模型配置校验


def _model(**overrides) -> ModelConfig:
    base = dict(
        id="", display_name="t", provider="deepseek",
        base_url="https://api.deepseek.com", model_id="deepseek-chat",
    )
    base.update(overrides)
    return ModelConfig(**base)


def test_save_model_rejects_empty_model_id(service):
    with pytest.raises(ValueError, match="模型 ID 不能为空"):
        service.save_model(_model(model_id="  "))


def test_save_model_rejects_empty_or_invalid_base_url(service):
    with pytest.raises(ValueError, match="Base URL 不能为空"):
        service.save_model(_model(base_url=""))
    with pytest.raises(ValueError, match="http:// 或 https://"):
        service.save_model(_model(base_url="api.deepseek.com/v1"))
    with pytest.raises(ValueError, match="http:// 或 https://"):
        service.save_model(_model(base_url="ftp://api.deepseek.com"))


def test_save_model_allows_route_placeholder_and_trims(service):
    placeholder = service.save_model(_model(provider="codex", base_url="", model_id=""))
    assert placeholder.provider == "codex"
    saved = service.save_model(_model(base_url="  https://api.deepseek.com  ", model_id=" deepseek-chat "))
    assert saved.base_url == "https://api.deepseek.com"
    assert saved.model_id == "deepseek-chat"
    assert service.get_model(saved.id) is not None