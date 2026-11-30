# repair/公共节点：报修 + 出口 + 身份 + 闲聊（拆自 graph.py，逻辑零改动）
from typing import Any

from .graph_common import (
    AgentState,
    GREETING_WORDS,
    INTRO_TEXT,
    REPAIR_STRONG_WORDS,
    TICKET_STATUS_CN,
    _current_user_id,
    _emit_progress,
)
from .llm import chat_once, get_repair_tips, polish_answer, rewrite_query
from .rag.repair_rag import retrieve_repair_clauses
from .tools.identity_tool import get_current_user
from .tools.java_client import JavaServiceError
from .tools.ticket_tools import create_ticket, list_tickets


def chat_node(state: AgentState) -> dict[str, Any]:
    answer = chat_once(
        state["message"],
        history_text=state.get("history_text"),
    )
    if state.get("resume_hint"):
        answer += "\n\n偷偷问一下，您的退租流程还在进行中，要接着办吗？"
    if not state.get("resume_hint"):
        pending = state.get("pending_repair")
        if pending and "想报修" not in (state.get("last_assistant") or ""):
            snippet = pending[:20] + ("…" if len(pending) > 20 else "")
            answer += f"\n\n那个俺想问一下，您刚才好像想报修（说的是“{snippet}”），还没说清楚具体问题呢，要继续吗？"
    return {"answer": answer}


def clarify_node(state: AgentState) -> dict[str, Any]:
    return {"answer": "可以报修。请补充一句具体问题和位置，例如：厨房水龙头漏水、卫生间门锁坏了。"}


def identity_node(state: AgentState) -> dict[str, Any]:
    _emit_progress(state, "verifying")
    if state.get("user_context"):
        return {"identity_status": "ok", "identity_error": None}
    token = state.get("token")
    if not token:
        return {"identity_status": "unauthorized", "identity_error": "missing bearer token"}
    try:
        user_context = get_current_user(token)
        return {"identity_status": "ok", "user_context": user_context, "identity_error": None}
    except JavaServiceError as exc:
        if exc.http_status == 401:
            return {"identity_status": "unauthorized", "identity_error": str(exc)}
        return {"identity_status": "error", "identity_error": str(exc)}
    except ValueError as exc:
        return {"identity_status": "unauthorized", "identity_error": str(exc)}


def auth_node(state: AgentState) -> dict[str, Any]:
    return {"answer": "请先登录后再办理租务；登录后我会自动识别当前用户，不需要你手动提供 tenant_id。"}


def error_node(state: AgentState) -> dict[str, Any]:
    return {"answer": f"身份服务暂时异常：{state.get('identity_error') or 'unknown error'}"}


def create_ticket_node(state: AgentState) -> dict[str, Any]:
    _emit_progress(state, "creating")
    ticket = create_ticket(
        tenant_id=_current_user_id(state),
        description=state["description"],
        request_id=state["request_id"],
    )
    return {
        "ticket": ticket,
        "last_ticket_id": int(ticket["id"]),
    }


def list_tickets_node(state: AgentState) -> dict[str, Any]:
    tickets = list_tickets(tenant_id=_current_user_id(state))
    return {"tickets": tickets}


def repair_consult_node(state: AgentState) -> dict[str, Any]:
    _emit_progress(state, "processing")
    message = state.get("message") or ""

    try:
        query = rewrite_query(message)
        hits = retrieve_repair_clauses(query, top_k=3)
    except Exception:
        hits = []

    rs = hits[0].get("rerank_score") if hits else None   # 顺手修：hits 为空原来会 IndexError
    if hits and rs is not None:
        ok = rs >= 0.3          # 重排正常：用它的分
    elif hits:
        ok = hits[0].get("vector_score", 0) >= 0.55   # 重排挂了：用向量分兜底
    else:
        ok = False
    if hits and ok:
        h = hits[0]
        lines = [ln.strip() for ln in h["text"].splitlines() if ln.strip()]
        excerpt = next((ln for ln in lines if not ln.startswith("#")), h["text"][:80])
        answer = f"{h['title']}：{excerpt}（依据 {h['doc_id']} {h['clause_no']}）"
    else:
        answer = "我暂时没查到对应维修条款；如果你要报修，可以直接描述具体问题。"

    if any(w in message for w in REPAIR_STRONG_WORDS):
        answer += "\n如果你是要报修，请告诉我具体位置和问题，例如：厨房水龙头漏水。"

    if state.get("resume_hint"):
        answer += "\n\n偷偷提醒你一下，您的退租流程还在进行中，要接着办吗？"
    if not state.get("resume_hint"):
        pending = state.get("pending_repair")
        if pending and "想报修" not in (state.get("last_assistant") or ""):
            snippet = pending[:20] + ("…" if len(pending) > 20 else "")
            answer += f"\n\n那个俺想问一下，您刚才好像想报修（说的是“{snippet}”），还没说清楚具体问题呢，要继续吗？"
    return {"answer": answer}


# ============================ 出口 ============================

def answer_node(state: AgentState) -> dict[str, Any]:
    if state.get("ticket"):
        ticket = state["ticket"]
        status_cn = TICKET_STATUS_CN.get(str(ticket.get("status", "")).upper(), "已登记")
        answer = f"已创建报修工单：编号 {ticket.get('id')}，当前状态：{status_cn}。"
        tips = get_repair_tips(state.get("description") or "")
        if tips:
            answer += f"\n\n💡 小建议：{tips}"
        else:
            answer += "\n\n💡 小建议：维修人员到达前，可先拍照记录问题位置，保持现场原状便于排查。"
        return {"answer": answer}

    if state.get("tickets") is not None:
        tickets = state["tickets"]
        lines = [f"查到 {len(tickets)} 条工单："]
        for t in tickets[:5]:
            status_cn = TICKET_STATUS_CN.get(str(t.get("status", "")).upper(), "已登记")
            lines.append(f"· 编号 {t.get('id')}：{t.get('description')}（{status_cn}）")
        return {"answer": "\n".join(lines)}

    return {"answer": state["answer"]}


def greeting_node(state: AgentState) -> dict[str, Any]:
    answer = INTRO_TEXT
    if state.get("resume_hint"):
        answer += "\n\n偷偷提醒你一下，您的退租流程还在进行中，要接着办吗？"
    if not state.get("resume_hint"):
        pending = state.get("pending_repair")
        if pending and "想报修" not in (state.get("last_assistant") or ""):
            snippet = pending[:20] + ("…" if len(pending) > 20 else "")
            answer += f"\n\n那个俺想问一下，您刚才好像想报修（说的是“{snippet}”），还没说清楚具体问题呢，要继续吗？"
    return {"answer": answer}


def persona_node(state: AgentState) -> dict[str, Any]:
    """风格层：有 persona 走流式润色（逐 token 推队列），失败或无 persona 原样返回。"""
    answer = state.get("answer") or ""
    persona = state.get("persona")
    if not answer or not persona or state.get("skip_persona"):
        return {"answer": answer}
    _emit_progress(state, "polishing")
    return {
        "answer": polish_answer(
            answer,
            persona,
            state.get("history_text"),
            progress=state.get("progress"),
        )
    }


def support_node(state: AgentState) -> dict[str, Any]:
    """敏感词兜底：停下一切业务路由，认真回应，且不过 persona 润色。"""
    return {
        "answer": (
            "我听到你说的话，我也很难受，但更多的是担心你呢，我在这儿呐，你有啥问题可以给我说。\n"
            "如果你此刻很难受，或有任何想伤害自己的念头，请先照顾好自己，给你一个温暖的抱抱呐：\n"
            "可以拨打北京心理危机研究与干预中心热线 010-82951332（24 小时），\n"
            "紧急情况请拨 110 / 120，也可以马上联系身边信任的人陪着你。\n"
            "我会一直在这里陪着你呢，等你状态好些，我们再聊。"
        ),
        "skip_persona": True,
    }