# 装配层：只负责 import 四模块 + 组装图。逻辑在 graph_common / graph_checkout / graph_repair / graph_routing。
from langgraph.graph import END, START, StateGraph

from .graph_common import (
    AgentState,
    DATE_RE,
    DISTRESS_WORDS,
    GREETING_WORDS,
    INTRO_TEXT,
    LOCATION_WORDS,
    REPAIR_STRONG_WORDS,
    TICKET_STATUS_CN,
    _clean_body,
    _current_user_id,
    _emit_progress,
    _extract_date,
    _infer_fuzzy_date,
    _is_greeting,
    _money,
    _parse_pairs,
    _split_kv,
    cget,
    needs_clarify,
    parse_query_command,
    parse_repair_command,
)
from .graph_checkout import (
    CANCEL_WORDS,
    CHECKOUT_CONTEXT_WORDS,
    CONFIRM_WORDS,
    EXPLICIT_CHECKOUT_WORDS,
    _apply_price_table,
    _extract_active_lease,
    _fallback_damage_basis,
    _format_settlement_detail,
    _load_active_case,
    _map_java_error,
    _normalize_damage,
    checkout_cancel_node,
    checkout_confirm_node,
    checkout_consult_node,
    checkout_context_node,
    checkout_damage_node,
    checkout_router_node,
    checkout_settlement_node,
    checkout_slot_node,
    checkout_start_node,
    has_checkout_context,
    route_after_checkout_context,
    route_after_checkout_router,
)
from .graph_repair import (
    answer_node,
    auth_node,
    chat_node,
    clarify_node,
    create_ticket_node,
    error_node,
    greeting_node,
    identity_node,
    list_tickets_node,
    persona_node,
    repair_consult_node,
    support_node,
)
from .graph_routing import (
    CASUAL_WORDS,
    POLICY_CONSULT_WORDS,
    REPAIR_CONSULT_WORDS,
    is_policy_consult,
    is_repair_consult,
    route_after_identity,
    route_after_understand,
    understand_node,
)


def build_graph():
    graph = StateGraph(AgentState)

    graph.add_node("understand_node", understand_node)
    graph.add_node("clarify_node", clarify_node)
    graph.add_node("identity_node", identity_node)
    graph.add_node("auth_node", auth_node)
    graph.add_node("error_node", error_node)
    graph.add_node("chat_node", chat_node)
    graph.add_node("create_ticket_node", create_ticket_node)
    graph.add_node("list_tickets_node", list_tickets_node)
    graph.add_node("answer_node", answer_node)
    graph.add_node("persona_node", persona_node)
    graph.add_node("greeting_node", greeting_node)
    graph.add_node("support_node", support_node)
    graph.add_node("repair_consult_node", repair_consult_node)

    graph.add_node("checkout_context_node", checkout_context_node)
    graph.add_node("checkout_router_node", checkout_router_node)
    graph.add_node("checkout_consult_node", checkout_consult_node)
    graph.add_node("checkout_start_node", checkout_start_node)
    graph.add_node("checkout_slot_node", checkout_slot_node)
    graph.add_node("checkout_damage_node", checkout_damage_node)
    graph.add_node("checkout_settlement_node", checkout_settlement_node)
    graph.add_node("checkout_confirm_node", checkout_confirm_node)
    graph.add_node("checkout_cancel_node", checkout_cancel_node)

    graph.add_edge(START, "understand_node")
    graph.add_conditional_edges(
        "understand_node",
        route_after_understand,
        {
            "clarify": "clarify_node",
            "repair": "identity_node",
            "query": "identity_node",
            "repair_consult": "repair_consult_node",
            "checkout": "identity_node",
            "chat": "chat_node",
            "greeting": "greeting_node",
            "support": "support_node",
            "checkout_consult": "checkout_consult_node",
        },
    )

    graph.add_conditional_edges(
        "identity_node",
        route_after_identity,
        {
            "create": "create_ticket_node",
            "query": "list_tickets_node",
            "checkout": "checkout_context_node",
            "unauthorized": "auth_node",
            "error": "error_node",
        },
    )

    graph.add_conditional_edges(
        "checkout_context_node",
        route_after_checkout_context,
        {
            "router": "checkout_router_node",
            "unauthorized": "auth_node",
            "error": "error_node",
            "answer": "answer_node",
        },
    )

    graph.add_conditional_edges(
        "checkout_router_node",
        route_after_checkout_router,
        {
            "consult": "checkout_consult_node",
            "start": "checkout_start_node",
            "slot": "checkout_slot_node",
            "damage": "checkout_damage_node",
            "settlement": "checkout_settlement_node",
            "confirm": "checkout_confirm_node",
            "cancel": "checkout_cancel_node",
            "answer": "answer_node",
        },
    )

    graph.add_edge("clarify_node", "answer_node")
    graph.add_edge("auth_node", "answer_node")
    graph.add_edge("repair_consult_node", "answer_node")
    graph.add_edge("error_node", "answer_node")
    graph.add_edge("chat_node", "answer_node")
    graph.add_edge("greeting_node", "answer_node")
    graph.add_edge("support_node", "answer_node")
    graph.add_edge("create_ticket_node", "answer_node")
    graph.add_edge("list_tickets_node", "answer_node")

    graph.add_edge("checkout_consult_node", "answer_node")
    graph.add_edge("checkout_start_node", "answer_node")
    graph.add_edge("checkout_slot_node", "answer_node")
    graph.add_edge("checkout_damage_node", "answer_node")
    graph.add_edge("checkout_settlement_node", "answer_node")
    graph.add_edge("checkout_confirm_node", "answer_node")
    graph.add_edge("checkout_cancel_node", "answer_node")

    # 出口：所有答案统一过风格层，再到终点
    graph.add_edge("answer_node", "persona_node")
    graph.add_edge("persona_node", END)

    return graph.compile()


agent_graph = build_graph()