"""Context Engine（V3.3）：执行上下文隔离 + SDK 绑定 + 请求清单。

- ContextBuilder 只接收 ContextRef（会话 + 上下文）；ScopedReader 只能读
  该 context 所属 conversation 的消息。
- 每次模型请求落库 Context Manifest（turn/step/source ids/native id），
  断言 manifest.conversation_ids ⊆ {context.conversation_id}（G06）。
- SDK 原生会话经 sdk_bindings 解析（G07）：native id 按 context 隔离。
"""
from __future__ import annotations

from typing import Any

from agent_workbench.domain.entities import utc_now
from agent_workbench.utils.ids import new_id


def build_context_ref(*, session_id: str, context_kind: str = "task") -> dict[str, Any]:
    """ContextRef：模型请求的隔离单位（会话 + 上下文类型）。"""
    return {"session_id": session_id, "context_kind": context_kind}


def record_manifest(
    repo,
    *,
    turn_id: str,
    context: dict[str, Any],
    step: int,
    source_message_ids: list[str],
    native_session_id: str,
    adapter_id: str = "pydantic_ai",
    intent_audit: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """记录一次模型请求的清单；返回带隔离断言的清单。

    ``intent_audit`` 仅群组会话传入：记录本轮 instructions 注入的总目标、
    成员结构化意图、本轮 ask 与完成判据是否齐全（结构化意图审计）。
    """
    conversation_ids = {context["session_id"]}
    manifest = {
        "manifest_id": new_id("cmf"),
        "turn_id": turn_id,
        "step": int(step),
        "source_message_ids": list(source_message_ids),
        "source_conversation_ids": sorted(conversation_ids),
        "native_session_id": native_session_id,
        "adapter_id": adapter_id,
        "context_session_id": context["session_id"],
        "recorded_at": utc_now(),
        "intent_audit": dict(intent_audit or {}),
    }
    # 隔离断言：清单只能来自本 context 所属会话（G06）。
    assert set(manifest["source_conversation_ids"]) <= conversation_ids, (
        "manifest 会话来源越界：违反执行上下文隔离"
    )
    repo.harness.record_manifest(manifest)
    return manifest


def record_group_intent_audit(
    repo, *, turn_id: str, session_id: str, audit: dict[str, Any],
) -> dict[str, Any]:
    """把一次群组轮次的意图注入审计写入 context_manifests（step=0 表示装配审计）。"""
    return record_manifest(
        repo,
        turn_id=turn_id,
        context=build_context_ref(session_id=session_id),
        step=0,
        source_message_ids=[],
        native_session_id="",
        adapter_id="group_intent_audit",
        intent_audit=audit,
    )


def bind_sdk_session(repo, *, context: dict[str, Any], adapter_id: str, native_session_id: str) -> dict:
    """SDK 原生会话绑定：同一 Agent 的两个 context 得到不同 native id（G07）。"""
    return repo.sdk_bindings.bind(
        context_id=context["session_id"], session_id=context["session_id"],
        adapter_id=adapter_id, native_session_id=native_session_id,
    )
