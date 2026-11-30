# 分诊台：意图识别 + 路由（拆自 graph.py，逻辑零改动；含历史注释，勿顺手清理）
from typing import Any

from .graph_checkout import (
    CANCEL_WORDS,
    CONFIRM_WORDS,
    EXPLICIT_CHECKOUT_WORDS,
    _load_active_case,
    has_checkout_context,
)
from .graph_common import (
    AgentState,
    DISTRESS_WORDS,
    REPAIR_STRONG_WORDS,
    _emit_progress,
    _extract_date,
    _infer_fuzzy_date,
    _is_greeting,
    needs_clarify,
    parse_query_command,
    parse_repair_command,
)
from .llm import extract_checkout_slots, extract_slots


POLICY_CONSULT_WORDS = (
    "能不能", "可以吗", "怎么", "如何", "怎样", "规定", "禁止", "要求",
    "安全吗", "允许", "怎么办", "在哪", "哪里",
)
CASUAL_WORDS = ("笨", "傻", "蠢", "垃圾", "废物", "讨厌", "滚开")


def is_policy_consult(message: str) -> bool:
    """通用条款咨询：报修/退租入口共用，按 scene 分流到对应知识问答。"""
    if any(w in message for w in CASUAL_WORDS):
        return False   # 闲聊/吐槽不抢咨询通道，交给 LLM 判
    return any(w in message for w in POLICY_CONSULT_WORDS) \
        and not any(w in message for w in REPAIR_STRONG_WORDS)


REPAIR_CONSULT_WORDS = (
    "谁承担", "谁出钱", "责任", "费用", "多少钱", "参考价", "价格",
    "自然老化", "人为损坏",
)


def is_repair_consult(message: str) -> bool:
    """
    报修域的政策/价格咨询：
    - 问维修责任
    - 问维修参考价
    但不抢退租域的押金/赔偿/结算问题。
    """
    return (not has_checkout_context(message)) and any(w in message for w in REPAIR_CONSULT_WORDS)


def understand_node(state: AgentState) -> dict[str, Any]:
    _emit_progress(state, "understanding")
    message = state["message"].strip()
    if any(w in message for w in DISTRESS_WORDS):
        return {"route": "support"}
    active_case = _load_active_case(state.get("token"))
    pending_case = (
        active_case is not None
        and str(active_case.get("status", "")).upper() in ("APPLYING", "AWAITING_CONFIRM")
    )
    scene_checkout = (state.get("scene") or "").upper() == "CHECKOUT"

    if parse_query_command(message):
        return {"route": "query"}

    rule_repair = parse_repair_command(message)
    if rule_repair:
        if needs_clarify(rule_repair["description"]):
            return {"route": "clarify", "pending_repair": message}
        return {
            "route": "repair",
            "description": rule_repair["description"],
            "request_id": rule_repair["request_id"],
        }
    # # 报修政策/价格咨询：不进 identity，不需要登录
    # if is_repair_consult(message):
    #     return {"route": "repair_consult", "resume_hint": pending_case}
    # # 报修政策/价格咨询：不进 identity，不需要登录
    # # 通用条款咨询兜底（两个入口共用）：能不能/怎么/规定/禁止类 → 知识问答
    # if is_policy_consult(message):
    #     if scene_checkout or has_checkout_context(message):
    #         return {"route": "checkout_consult"}
    #     return {"route": "repair_consult"}

    strong_repair = any(w in message for w in REPAIR_STRONG_WORDS) and not has_checkout_context(message)
    explicit_checkout_signal = any(w in message for w in EXPLICIT_CHECKOUT_WORDS)
    if active_case is None and not has_checkout_context(message) and not explicit_checkout_signal and _is_greeting(message):
        return {"route": "greeting", "resume_hint": pending_case}

    checkout_allowed = (
            active_case is not None
            or has_checkout_context(message)
            or explicit_checkout_signal
            or scene_checkout
            or state.get("last_route") == "CHECKOUT"
    )

    # 第一层：LLM 抽取
    checkout_slots = extract_checkout_slots(message,has_active_case=active_case is not None) if checkout_allowed else None
    if checkout_slots:
        if checkout_slots["move_out_date"] is None and len(message) <= 10:
            date_str = _extract_date(message) or _infer_fuzzy_date(message)
            if date_str:
                checkout_slots["move_out_date"] = date_str
        return {
            "route": "checkout",
            "checkout_intent": checkout_slots["intent"],
            "move_out_date": checkout_slots["move_out_date"],
            "damage_items": checkout_slots["damage_items"],
            "confirm_signal": checkout_slots["confirm_signal"],
            "cancel_signal": checkout_slots["cancel_signal"],
            "side_question": checkout_slots["side_question"],
        }

    # 第二层：本地规则兜底（进入条件：有活跃单，或明确退租表达）
    if not strong_repair and (
            active_case is not None
            or explicit_checkout_signal
            or scene_checkout
            or state.get("last_route") == "CHECKOUT"
    ):
        base = {
            "route": "checkout",
            "checkout_intent": "damage_report",
            "move_out_date": None,
            "damage_items": [],
            "confirm_signal": False,
            "cancel_signal": False,
            "side_question": None,
        }
        if any(w in message for w in CANCEL_WORDS):
            return {**base, "checkout_intent": "checkout_cancel", "cancel_signal": True}
        if any(w in message for w in CONFIRM_WORDS):
            return {**base, "checkout_intent": "checkout_confirm", "confirm_signal": True}
        date_str = _extract_date(message)
        if date_str:
            return {**base, "checkout_intent": "checkout_apply", "move_out_date": date_str}
        # return base

    # 第三层：报修/查询/闲聊
    slots = extract_slots(message)
    if slots and slots.get("intent") == "repair":
        description = slots.get("description")
        complete = slots.get("description_complete")
        if complete is None:
            complete = not needs_clarify(description)   # LLM 没给判断 → 关键词备胎顶上
        if not complete:
            return {"route": "clarify", "pending_repair": message}
        return {
            "route": "repair",
            "description": description.strip(),
            "request_id": slots.get("request_id"),
        }
    if slots and slots.get("intent") == "query":
        return {"route": "query"}
    if slots and slots.get("intent") == "consult":
        if scene_checkout or has_checkout_context(message):
            return {"route": "checkout_consult"}
        return {"route": "repair_consult"}
    # 关键词兜底（换岗后）：只在 LLM 缺席（抽取失败）时顶班判咨询
    if is_repair_consult(message):
        return {"route": "repair_consult", "resume_hint": pending_case}
    if is_policy_consult(message):
        if scene_checkout or has_checkout_context(message):
            return {"route": "checkout_consult"}
        return {"route": "repair_consult"}
    return {"route": "chat", "resume_hint": pending_case}


VALID_ROUTES = {
    "clarify", "repair", "query", "repair_consult",
    "checkout", "chat", "greeting", "support", "checkout_consult",
}


def route_after_understand(state: AgentState) -> str:
    route = state["route"]
    if route not in VALID_ROUTES:
        # 未知路由：降级到闲聊兜底，绝不让图在映射查找处崩掉
        print(f"[route] unknown route {route!r}, fallback to chat")
        route = "chat"
    extra = f" intent={state.get('checkout_intent')}" if route == "checkout" else ""
    print(f"[route] {state['message'][:40]!r} -> {route}{extra}")
    return route


def route_after_identity(state: AgentState) -> str:
    status = state.get("identity_status")
    if status == "ok":
        if state["route"] == "repair":
            return "create"
        if state["route"] == "checkout":
            return "checkout"
        return "query"
    if status == "unauthorized":
        return "unauthorized"
    return "error"