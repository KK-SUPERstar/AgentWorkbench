"""会话消息分页：`tail` 首屏减量与 `before` 游标的边界。

不连 HTTP、不连模型：直接驱动路由函数的真实分支，用最小 fake service 提供
升序消息列表，验证：
- `tail=true` 返回末尾 limit 条，且只在真有更早消息时 `has_more`；
- `before=<id>` 返回严格早于该 id 的最近 limit 条；
- 恰好剩 limit 条（index == limit）时不得误报 `has_more`。
"""

from __future__ import annotations

import asyncio

from agent_workbench.api.routers.sessions import messages


class _Row:
    def __init__(self, index: int) -> None:
        self.id = f"m{index:03d}"
        self.role = "user"
        self.content = str(index)


class _Service:
    def __init__(self, count: int) -> None:
        self._rows = [_Row(i) for i in range(count)]

    def get_session(self, session_id: str):
        return True  # 路由守卫：会话存在

    def messages(self, session_id: str):
        assert session_id == "s1"
        return list(self._rows)


def _call(service, *, limit=500, offset=0, before=None, tail=False) -> dict:
    # 直接调用路由函数时 FastAPI 的 Query 默认值不会被解析，必须显式传全。
    return asyncio.run(messages(
        "s1", limit=limit, offset=offset, before=before, tail=tail, service=service,
    ))


def test_tail_returns_last_window_and_reports_has_more():
    service = _Service(300)
    page = _call(service, limit=120, tail=True)
    assert len(page["items"]) == 120
    assert page["items"][-1]["id"] == "m299"
    assert page["has_more"] is True


def test_tail_equal_to_total_has_no_more():
    service = _Service(120)
    page = _call(service, limit=120, tail=True)
    assert len(page["items"]) == 120
    assert page["has_more"] is False


def test_before_returns_strictly_older_window():
    service = _Service(300)
    page = _call(service, limit=120, before="m250")
    assert page["items"][-1]["id"] == "m249"
    assert page["items"][0]["id"] == "m130"
    assert page["has_more"] is True


def test_before_exactly_limit_older_has_no_more():
    """index == limit：窗口正好覆盖最前面 limit 条，不能再报 has_more。"""
    service = _Service(300)
    page = _call(service, limit=120, before="m120")
    assert page["items"][0]["id"] == "m000"
    assert page["items"][-1]["id"] == "m119"
    assert page["has_more"] is False


def test_unknown_before_returns_empty_without_more():
    service = _Service(10)
    page = _call(service, limit=5, before="nope")
    assert page["items"] == []
    assert page["has_more"] is False
