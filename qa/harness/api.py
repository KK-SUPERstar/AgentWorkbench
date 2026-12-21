"""带认证的最小 API 客户端，供 Hypothesis / Schemathesis 之外的自定义断言使用。"""

from __future__ import annotations

import time
from typing import Any

import httpx


class ApiError(AssertionError):
    def __init__(self, method: str, path: str, status: int, body: Any) -> None:
        super().__init__(f"{method} {path} -> {status}: {body}")
        self.status = status
        self.body = body


class Api:
    def __init__(self, base_url: str, token: str, timeout: float = 60.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.client = httpx.Client(
            base_url=self.base_url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=timeout,
        )

    def close(self) -> None:
        self.client.close()

    # ------------------------------------------------------------------ core
    def request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        response = self.client.request(method, path, **kwargs)
        return response

    def ok(self, method: str, path: str, *, expect: tuple[int, ...] = (200, 201), **kwargs: Any) -> Any:
        response = self.request(method, path, **kwargs)
        if response.status_code not in expect:
            raise ApiError(method, path, response.status_code, _safe_json(response))
        return _safe_json(response)

    def get(self, path: str, **kwargs: Any) -> Any:
        return self.ok("GET", path, **kwargs)

    def post(self, path: str, payload: Any = None, **kwargs: Any) -> Any:
        return self.ok("POST", path, json=payload, **kwargs)

    def patch(self, path: str, payload: Any = None, **kwargs: Any) -> Any:
        return self.ok("PATCH", path, json=payload, **kwargs)

    def delete(self, path: str, **kwargs: Any) -> Any:
        return self.ok("DELETE", path, **kwargs)

    # --------------------------------------------------------------- helpers
    def status_of(self, method: str, path: str, **kwargs: Any) -> int:
        return self.request(method, path, **kwargs).status_code

    def send(self, session_id: str, text: str, **extra: Any) -> Any:
        return self.post(f"/sessions/{session_id}/messages", {"text": text, **extra})

    def messages(self, session_id: str, limit: int = 200) -> list[dict[str, Any]]:
        payload = self.get(f"/sessions/{session_id}/messages", params={"limit": limit})
        return payload.get("items") or payload.get("messages") or []

    def wait_session_idle(self, session_id: str, timeout: float = 90.0) -> dict[str, Any]:
        """等待会话离开 running/tool 状态；返回最后一次会话快照。"""
        deadline = time.time() + timeout
        last: dict[str, Any] = {}
        while time.time() < deadline:
            last = self.get(f"/sessions/{session_id}")
            status = str(last.get("status") or "")
            if status not in {"running", "queued", "tool", "connecting"}:
                return last
            time.sleep(0.4)
        raise AssertionError(f"会话 {session_id} 在 {timeout}s 内未进入稳定状态：{last.get('status')}")

    def wait_message_containing(self, session_id: str, needle: str, timeout: float = 60.0) -> dict[str, Any]:
        deadline = time.time() + timeout
        while time.time() < deadline:
            for message in self.messages(session_id):
                if needle in str(message.get("content") or ""):
                    return message
            time.sleep(0.3)
        raise AssertionError(f"会话 {session_id} 未在 {timeout}s 内出现包含 {needle!r} 的消息")


def _safe_json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except Exception:  # noqa: BLE001
        return {"raw": response.text[:2000]}
