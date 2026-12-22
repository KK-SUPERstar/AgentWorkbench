"""结构化意图（Structured Intent）：成员意图、本轮 ask、意图信号与注入审计。

对应审计结论「能注入，但结构化意图目前不是一等公民」的语义层补齐：

- **成员意图**：向后兼容 legacy 纯字符串；结构化对象字段为
  ``role``（角色）/ ``goal``（本协作中的目标）/ ``scope``（做什么/不做什么）/
  ``done_criteria``（完成判据）/ ``handoff_rule``（交接规则）。
- **本轮 ask**：relay 投递头按「目标成员的意图」生成结构化要求
  （from / intent_ref / ask / expected_action / done_criteria），接收方一眼知道
  「为什么给我、要我做什么、做到什么算完」，而不是只收到上一位的原文。
- **意图信号**：成员可显式产出 ``blocked`` / ``need_info`` / ``handoff``，
  前两者暂停接力等待人工处理，后者仅声明正常交接。
- **注入审计**：``audit_injection`` 产出可落库的 ``intent_audit``，由
  ``context_manifests.intent_audit_json`` 持久化，供 API / 测试核对每轮注入。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

INTENT_FIELDS = ("role", "goal", "scope", "done_criteria", "handoff_rule")
INTENT_FIELD_LIMIT = 2000
INTENT_TEXT_LIMIT = 4000
INTENT_SIGNAL_KINDS = ("blocked", "need_info", "handoff")
INTENT_THINKING_VALUES = ("off", "high")
INTENT_PAUSING_SIGNALS = ("blocked", "need_info")
SIGNAL_LABELS = {
    "blocked": "受阻（blocked）",
    "need_info": "需要澄清（need_info）",
    "handoff": "声明交接（handoff）",
}
_FIELD_LABELS = {
    "role": "角色",
    "goal": "目标",
    "scope": "范围与边界",
    "done_criteria": "完成判据",
    "handoff_rule": "交接规则",
}


def _clean(value: Any, limit: int) -> str:
    return str(value or "").strip()[:limit]


def is_structured_intent(raw: Any) -> bool:
    """是否携带任一结构化字段（纯字符串 / 空对象不算）。"""
    if not isinstance(raw, dict):
        return False
    if _clean(raw.get("thinking"), 16).lower() == "high":
        return True
    return any(_clean(raw.get(key), 1) for key in INTENT_FIELDS)


def normalize_intent(raw: Any) -> str | dict[str, Any] | None:
    """归一化成员意图：legacy 字符串保持字符串，结构化对象归一为字段字典。

    ``thinking`` 是群组成员级二态开关：只保留 ``high``，``off`` / 缺省省略，
    以保持未启用 thinking 的旧意图 ``intent_ref`` 哈希不变。
    """
    if raw is None:
        return None
    if isinstance(raw, str):
        text = raw.strip()[:INTENT_TEXT_LIMIT]
        return text or None
    if isinstance(raw, dict):
        fields = {key: _clean(raw.get(key), INTENT_FIELD_LIMIT) for key in INTENT_FIELDS}
        text = _clean(raw.get("text"), INTENT_TEXT_LIMIT)
        thinking = _clean(raw.get("thinking"), 16).lower()
        high = thinking == "high"
        if any(fields.values()) or high:
            result: dict[str, Any] = {key: value for key, value in fields.items() if value}
            if text:
                result["text"] = text
            if high:
                result["thinking"] = "high"
            return result
        return text or None
    text = _clean(raw, INTENT_TEXT_LIMIT)
    return text or None


def intent_fields(raw: Any) -> dict[str, str]:
    """归一为字段字典：legacy 字符串映射到 goal；缺省字段为空串。"""
    normalized = normalize_intent(raw)
    empty = {key: "" for key in INTENT_FIELDS}
    if not normalized:
        return empty
    if isinstance(normalized, str):
        return {**empty, "goal": normalized}
    return {**empty, **{key: normalized.get(key, "") for key in INTENT_FIELDS}}


def intent_ref(raw: Any) -> str:
    """意图引用：按归一化内容取稳定短哈希；空意图返回空串。"""
    normalized = normalize_intent(raw)
    if not normalized:
        return ""
    payload = json.dumps(normalized, ensure_ascii=False, sort_keys=True)
    return "intent:" + hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


def render_member_intent(raw: Any) -> str:
    """渲染为注入 instructions 的文本（结构化字段带标签，legacy 字符串原样）。"""
    normalized = normalize_intent(raw)
    if not normalized:
        return ""
    if isinstance(normalized, str):
        return normalized
    lines = [
        f"{_FIELD_LABELS[key]}：{normalized[key]}"
        for key in INTENT_FIELDS
        if normalized.get(key)
    ]
    if normalized.get("text"):
        lines.append(f"补充：{normalized['text']}")
    return "\n".join(lines)


def build_intent_ask(
    *,
    from_name: str = "",
    from_session_id: str = "",
    raw_intent: Any = None,
    round_no: int = 0,
    target_name: str = "",
) -> dict[str, Any] | None:
    """按目标成员意图构造本轮结构化 ask；目标没有意图时返回 None。"""
    if not render_member_intent(raw_intent):
        return None
    fields = intent_fields(raw_intent)
    parts: list[str] = []
    if fields["role"]:
        parts.append(f"以「{fields['role']}」身份")
    if fields["goal"]:
        parts.append(f"完成你的职责：{fields['goal']}")
    if not parts:
        parts.append("确认上一位输出并推进你的职责部分")
    ask_text = "；".join(parts)
    expected = fields["handoff_rule"] or (
        f"把可交接的产出交给下一位（来自 {from_name}）" if from_name else "把可交接的产出交给下一位"
    )
    return {
        "from": from_name,
        "from_session_id": from_session_id,
        "target": target_name,
        "round_no": int(round_no or 0),
        "intent_ref": intent_ref(raw_intent),
        "ask": ask_text[:INTENT_FIELD_LIMIT],
        "expected_action": expected[:INTENT_FIELD_LIMIT],
        "done_criteria": fields["done_criteria"][:INTENT_FIELD_LIMIT],
    }


def render_intent_ask(ask: dict[str, Any] | None) -> str:
    """把本轮结构化 ask 渲染为接力投递头中的文本块。"""
    if not ask:
        return ""
    lines = ["", "【本轮意图（交给你的结构化要求）】"]
    if ask.get("target"):
        lines.append(f"给：{ask['target']}")
    lines.append(f"来自：{ask.get('from') or '上一位发言者'}")
    if ask.get("ask"):
        lines.append(f"本轮任务：{ask['ask']}")
    if ask.get("expected_action"):
        lines.append(f"期望动作：{ask['expected_action']}")
    if ask.get("done_criteria"):
        lines.append(f"完成判据（满足后视为你这一部分完成）：{ask['done_criteria']}")
    if ask.get("intent_ref"):
        lines.append(f"意图引用：{ask['intent_ref']}")
    lines.append("请围绕「本轮任务」执行并给出可交接的产出，不要只转发上一位输出。")
    return "\n".join(lines)


def audit_injection(
    *,
    raw_intent: Any = None,
    group_objective: str = "",
    handoff: str = "",
    round_no: int = 0,
    effective_thinking: str | None = None,
    downgraded_reason: str | None = None,
) -> dict[str, Any]:
    """生成可落库的注入审计：总目标是否存在、成员意图是否结构化、本轮 ask 是否成立。

    ``effective_thinking`` 是 AW 解析降级后、准备交给模型适配器的生效档位，
    不是仅配置意图；在标准 Pydantic AI OpenAI-compatible 路径，工厂 profile
    保证 ``high`` 实际以 ``reasoning_effort="high"`` 下发，审计应与出站一致。
    若适配器/供应商不使用该字段（如 Codex 原生、非 OpenAI 思考协议），以实际
    出站参数为准，不能仅凭本字段判断模型内部是否思考。
    """
    fields = intent_fields(raw_intent)
    normalized = normalize_intent(raw_intent)
    configured_thinking = (
        "high"
        if isinstance(normalized, dict) and normalized.get("thinking") == "high"
        else "off"
    )
    effective = effective_thinking if effective_thinking is not None else configured_thinking
    structured = is_structured_intent(raw_intent)
    has_intent = bool(render_member_intent(raw_intent))
    legacy = has_intent and not structured
    ask = build_intent_ask(raw_intent=raw_intent, round_no=round_no) if has_intent else None
    missing = (
        [key for key in ("goal", "done_criteria") if not fields.get(key)]
        if structured or legacy
        else []
    )
    passed = True
    if structured:
        passed = bool(ask and ask.get("ask")) and not missing
    elif legacy:
        # legacy 纯字符串仍兼容执行，但审计必须显式失败，供
        # intent_audit_warning 统计与 INTENT_REQUIRE_STRUCTURED 清零判断。
        passed = False
    return {
        "group_objective_present": bool(str(group_objective or "").strip()),
        "has_intent": has_intent,
        "structured": structured,
        "legacy": legacy,
        "fields": {key: bool(fields.get(key)) for key in INTENT_FIELDS},
        "ask": ask or {},
        "handoff": handoff or "",
        "thinking": configured_thinking,
        "effective_thinking": effective,
        "downgraded_reason": downgraded_reason,
        "missing": missing,
        "passed": passed,
    }