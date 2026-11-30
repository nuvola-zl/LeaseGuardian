# checkout 域：常量 + 工具函数 + 节点（拆自 graph.py，逻辑零改动）
import re
from typing import Any, Optional

from .graph_common import AgentState, _current_user_id, _emit_progress, _money, cget
from .llm import rewrite_query
from .rag.repair_rag import retrieve_repair_clauses
from .tools.checkout_rag import retrieve_checkout_clauses, retrieve_first_checkout_clause
from .tools.checkout_tools import (
    checkout_add_damage,
    checkout_cancel,
    checkout_confirm,
    checkout_create,
    checkout_current,
    checkout_generate_settlement,
    checkout_settlement_detail,
    checkout_update_move_out,
)
from .tools.identity_tool import get_current_user
from .tools.java_client import JavaServiceError


CHECKOUT_CONTEXT_WORDS = (
    "退租", "退房", "搬离", "结算", "押金", "到期", "赔偿",
    "退租单", "剩余租金", "不住了", "确认退租", "取消退租",
)

CONFIRM_WORDS = ("确认", "好的", "好", "行", "可以", "就这样", "没问题")
EXPLICIT_CHECKOUT_WORDS = ("我要退租", "申请退租", "确认退租", "取消退租", "办理退租")
CANCEL_WORDS = ("取消", "不退了", "反悔", "先不退", "再想想")


def _extract_active_lease(user_context: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if not user_context:
        return None
    # /auth/me 返回扁平结构：租约字段直接在顶层（status/monthly_rent/...），
    # 历史代码按嵌套 lease 找永远落空；这里兼容两种形态。
    lease = user_context.get("lease") or user_context.get("active_lease")
    if isinstance(lease, dict):
        return lease
    if user_context.get("status") is not None:
        return {
            "status": user_context.get("status"),
            "monthly_rent": user_context.get("monthly_rent"),
            "deposit": user_context.get("deposit"),
            "start_date": user_context.get("start_date"),
            "end_date": user_context.get("end_date"),
        }
    return None


def _load_active_case(token: Optional[str]) -> Optional[dict[str, Any]]:
    """understand 阶段预查活跃退租单；查不到/失败都返回 None（走无单逻辑）。"""
    if not token:
        return None
    try:
        user_context = get_current_user(token)
        return checkout_current(int(user_context["user_id"]))
    except Exception:
        return None


def _map_java_error(exc: JavaServiceError) -> str:
    if exc.code == "A02010":
        return "俺不是笨笨ai哦，搬离日不能是过去的日期呢，请重新告诉我您打算哪天搬离。"
    if exc.http_status == 401:
        return "登录已失效，请重新登录。"
    if exc.http_status == 404:
        if exc.code == "A02002":
            return "您当前没有生效中的租约，无需办理退租。"
        return "没有查到对应单据。"
    if exc.http_status == 409:
        msg = str(exc)
        if "pending manual review" in msg:
            return "还有损坏项待人工核定，暂时不能确认退租。"
        if "version mismatch" in msg or "changed concurrently" in msg:
            return "单据状态已更新，请重新查看最新明细后再确认。"
        return "当前状态已变化，请重新查看退租进度。"
    if exc.http_status and exc.http_status >= 500:
        return "系统开小差了，请稍后再试。"
    return str(exc)


def _fallback_damage_basis() -> tuple[str, str, str]:
    """优先走 RAG；检索失败才用兜底文案。"""
    clause = retrieve_first_checkout_clause("人为损坏 赔偿 责任 自然老化")
    if clause:
        return clause["doc_id"], clause["clause_no"], clause["text"][:200]
    return (
        "checkout_policy",
        "CLAUSE-DAMAGE",
        "人为损坏应赔偿，自然老化不赔；金额以人工核定为准。",
    )


def _format_settlement_detail(detail: dict[str, Any]) -> str:
    case = cget(detail, "checkoutCase", "checkout_case", default={}) or {}
    bill = detail.get("bill")
    items = cget(detail, "billItems", "bill_items", default=[]) or []
    damages = cget(detail, "damageItems", "damage_items", default=[]) or []

    if not bill:
        return "结算明细还没生成。"

    lines = ["退租结算明细："]
    for item in items:
        direction = item.get("direction")
        sign = "+" if direction == "REFUND" else "-"
        extra = ""
        if cget(item, "itemCode", "item_code") == "UNUSED_RENT":
            extra = f"（{cget(item, 'months', default=0)} 个月 × {_money(cget(item, 'monthlyRent', 'monthly_rent'))}）"
        lines.append(f"{sign} {cget(item, 'itemName', 'item_name', default='')}{extra}: {_money(item.get('amount'))}")

    lines.append(f"应退总额: {_money(bill.get('amount'))}")

    pending = cget(case, "hasPendingDamage", "has_pending_damage", default=False) or any(
        d.get("reviewStatus") == "PENDING" or d.get("review_status") == "PENDING" for d in damages
    )
    if pending:
        lines.append("注意：有损坏项待人工核定，暂时不能确认退租。")
    else:
        lines.append("确认后 1-3 个工作日到账（演示数据）；确认前可免费取消。")
        lines.append("您确认退租吗？")

    return "\n".join(lines)


def _normalize_damage(item: dict[str, Any]) -> dict[str, Any]:
    basis_doc_id = item.get("basis_doc_id")
    basis_clause_no = item.get("basis_clause_no")
    basis_excerpt = item.get("basis_excerpt")
    if item.get("responsibility") == "TENANT" and (not basis_doc_id or not basis_clause_no or not basis_excerpt):
        basis_doc_id, basis_clause_no, basis_excerpt = _fallback_damage_basis()
    return {
        "item_name": item["item_name"],
        "description": item.get("description"),
        "responsibility": item["responsibility"],
        "reference_amount": item.get("reference_amount"),
        "basis_doc_id": basis_doc_id,
        "basis_clause_no": basis_clause_no,
        "basis_excerpt": basis_excerpt,
    }


def _apply_price_table(item: dict[str, Any]) -> dict[str, Any]:
    """退租损坏估价：价目条款查到 → 用条款价（有据可依）；查不到 → 保留模型估价但打标，话术里注明以人工核定为准。"""
    try:
        hits = retrieve_repair_clauses(f"{item['item_name']} 维修 参考价 赔偿", top_k=1)
        hit = hits[0] if hits else None
        if hit and item["item_name"] in hit["text"]:
            m = re.search(r"(\d+(?:\.\d+)?)\s*元", hit["text"])
            if m:
                return {**item, "reference_amount": float(m.group(1)), "price_estimated": False}
        return {**item, "price_estimated": True}
    except Exception:
        return {**item, "price_estimated": True}


def has_checkout_context(message: str) -> bool:
    return any(w in message for w in CHECKOUT_CONTEXT_WORDS)


def checkout_context_node(state: AgentState) -> dict[str, Any]:
    _emit_progress(state, "querying")
    if state.get("identity_status") != "ok":
        return {"checkout_error": "identity not ok", "checkout_next": "answer"}

    tenant_id = _current_user_id(state)
    try:
        termination_case = checkout_current(tenant_id)
        active_lease = _extract_active_lease(state.get("user_context"))
        return {
            "termination_case": termination_case,
            "active_lease": active_lease,
            "missing_slots": [] if termination_case else ["case"],
            "checkout_next": "router",
        }
    except JavaServiceError as exc:
        return {
            "checkout_error": str(exc),
            "answer": _map_java_error(exc),
            "checkout_next": "answer",
        }


def route_after_checkout_context(state: AgentState) -> str:
    if state.get("identity_status") != "ok":
        return "unauthorized"
    return state.get("checkout_next") or "router"


def checkout_router_node(state: AgentState) -> dict[str, Any]:
    case = state.get("termination_case")
    message = state.get("message") or ""
    intent = state.get("checkout_intent")
    lease = state.get("active_lease") or {}

    if lease.get("status") == "EXPIRED":
        return {"checkout_next": "answer", "answer": "您的合同已到期，无需退租流程。"}

    if case is None:
        if intent == "checkout_consult" or state.get("side_question"):
            return {"checkout_next": "consult"}
        if intent in {"checkout_apply", "damage_report"}:
            # 开单授权校验：LLM 说"要办"不算数，用户必须明说（无明词 → 降级咨询）
            message = state.get("message") or ""
            if not any(w in message for w in EXPLICIT_CHECKOUT_WORDS):
                return {"checkout_next": "consult"}
            return {"checkout_next": "start"}
        return {"checkout_next": "answer", "answer": "当前没有进行中的退租单；如果你想退租，我可以直接帮你发起。"}

    status = case.get("status")
    if status not in ("APPLYING", "AWAITING_CONFIRM"):
        return {"checkout_next": "answer", "answer": "该退租流程已结束。"}

    case_move_out = cget(case, "moveOutDate", "move_out_date")

    # 取消永远最高优先
    if state.get("cancel_signal") or intent == "checkout_cancel":
        return {"checkout_next": "cancel"}

    if status == "APPLYING":
        if state.get("move_out_date"):
            return {"checkout_next": "slot"}
        if intent == "checkout_consult" or state.get("side_question"):
            return {"checkout_next": "consult", "resume_prompt": True}
        if case_move_out is None:
            return {"checkout_next": "slot"}
        if intent == "checkout_confirm":
            return {"checkout_next": "answer", "answer": "结算明细还没出，我算好了给您过目。"}
        return {"checkout_next": "damage"}

    # AWAITING_CONFIRM
    # AWAITING_CONFIRM：资金动作。"确认"要算数，前提是用户说出了明词，或 AI 上一句刚问过确认/刚展示过结算
    if state.get("confirm_signal") or intent == "checkout_confirm":
        last_assistant = state.get("last_assistant") or ""
        asked = any(t in last_assistant for t in ("确认退租", "确认吗", "确定退租"))
        said = any(t in message for t in ("确认", "确定", "就这样", "没问题"))
        if said or asked:
            return {"checkout_next": "confirm"}
        return {"checkout_next": "answer", "answer": "结算明细已出，您确认退租吗？确认前可以免费取消。"}
    if intent == "damage_report" or state.get("damage_items"):
        return {"checkout_next": "damage"}
    if intent == "checkout_consult" or state.get("side_question"):
        return {"checkout_next": "consult", "resume_prompt": True}
    return {"checkout_next": "answer", "answer": "结算明细已出，您确认退租吗？确认前也可以免费取消。"}


def route_after_checkout_router(state: AgentState) -> str:
    return state.get("checkout_next") or "answer"


def checkout_consult_node(state: AgentState) -> dict[str, Any]:
    _emit_progress(state, "processing")
    message = state.get("message") or ""
    case = state.get("termination_case")

    try:
        query = rewrite_query(message)
        hits = retrieve_checkout_clauses(query, top_k=3)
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
        body = f"{h['title']}：{excerpt}（依据 {h['doc_id']} {h['clause_no']}）"
    else:
        body = "退租流程是：发起退租、确认搬离日、登记损坏、出具结算明细，最后由您确认；确认前可免费取消。"

    if case and case.get("status") in ("APPLYING", "AWAITING_CONFIRM"):
        answer = f"{body}\n刚才的退租流程还在进行中，您要继续吗？"
    else:
        answer = f"{body}\n需要帮您办理退租吗？"

    return {"answer": answer}


def checkout_start_node(state: AgentState) -> dict[str, Any]:
    _emit_progress(state, "processing")
    tenant_id = _current_user_id(state)
    move_out_date = state.get("move_out_date")

    try:
        case = checkout_create(tenant_id, move_out_date)
    except JavaServiceError as exc:
        if exc.http_status == 409:
            try:
                case = checkout_current(tenant_id)
            except JavaServiceError:
                return {"answer": _map_java_error(exc)}
            if case is None:
                return {"answer": _map_java_error(exc)}
        else:
            return {"answer": _map_java_error(exc)}

    if cget(case, "moveOutDate", "move_out_date") is None:
        return {
            "termination_case": case,
            "answer": "已开始受理退租。您打算哪天搬离？直接告诉我日期就行，比如 3 月 15 日。",
        }

    return {
        "termination_case": case,
        "answer": "退租单已创建。办理前需要登记一下：房间内有物品损坏吗？没有就说“没有”。",
    }


def checkout_slot_node(state: AgentState) -> dict[str, Any]:
    _emit_progress(state, "processing")
    tenant_id = _current_user_id(state)
    case = state.get("termination_case")
    if not case:
        return {"answer": "当前没有进行中的退租单。"}

    move_out_date = state.get("move_out_date")
    if not move_out_date:
        return {"answer": "您打算哪天搬离？直接告诉我日期就行，比如 3 月 15 日。"}

    try:
        updated = checkout_update_move_out(tenant_id, case["id"], move_out_date)
        return {
            "termination_case": updated,
            "answer": "已记录搬离日。房间内是否有物品损坏？没有就说“没有”。",
        }
    except JavaServiceError as exc:
        return {"answer": _map_java_error(exc)}


def checkout_damage_node(state: AgentState) -> dict[str, Any]:
    _emit_progress(state, "processing")
    tenant_id = _current_user_id(state)
    case = state.get("termination_case")
    if not case:
        return {"answer": "当前没有进行中的退租单。"}

    if cget(case, "moveOutDate", "move_out_date") is None:
        return {"answer": "请先告诉我您打算哪天搬离，比如 3 月 15 日。"}

    try:
        estimated_names: list[str] = []
        for raw in state.get("damage_items") or []:
            item = _normalize_damage(raw)
            if item["responsibility"] == "TENANT":
                item = _apply_price_table(item)
                if item.get("price_estimated"):
                    estimated_names.append(item["item_name"])
            checkout_add_damage(
                tenant_id=tenant_id,
                case_id=case["id"],
                item_name=item["item_name"],
                description=item["description"],
                responsibility=item["responsibility"],
                reference_amount=item["reference_amount"],
                basis_doc_id=item["basis_doc_id"],
                basis_clause_no=item["basis_clause_no"],
                basis_excerpt=item["basis_excerpt"],
            )

        checkout_generate_settlement(tenant_id, case["id"])
        detail = checkout_settlement_detail(tenant_id, case["id"])
        answer = _format_settlement_detail(detail)
        if estimated_names:
            answer += "\n（注：" + "、".join(estimated_names) + "的赔偿为参考估价，最终以人工核定为准。）"
        return {
            "checkout_detail": detail,
            "answer": answer,
        }
    except JavaServiceError as exc:
        return {"answer": _map_java_error(exc)}


def checkout_settlement_node(state: AgentState) -> dict[str, Any]:
    _emit_progress(state, "processing")
    tenant_id = _current_user_id(state)
    case = state.get("termination_case")
    if not case:
        return {"answer": "当前没有进行中的退租单。"}

    try:
        checkout_generate_settlement(tenant_id, case["id"])
        detail = checkout_settlement_detail(tenant_id, case["id"])
        return {
            "checkout_detail": detail,
            "answer": _format_settlement_detail(detail),
        }
    except JavaServiceError as exc:
        return {"answer": _map_java_error(exc)}


def checkout_confirm_node(state: AgentState) -> dict[str, Any]:
    _emit_progress(state, "processing")
    tenant_id = _current_user_id(state)
    case = state.get("termination_case")

    if not case:
        return {"answer": "当前没有进行中的退租单。"}
    if case.get("status") != "AWAITING_CONFIRM":
        return {"answer": "当前没有待确认的退租结算。"}

    version = int(cget(case, "settlementVersion", "settlement_version", default=0))
    try:
        checkout_confirm(tenant_id, case["id"], version)
        return {"answer": "退租完成，房间已释放，模拟退款将在 1-3 个工作日到账。"}
    except JavaServiceError as exc:
        return {"answer": _map_java_error(exc)}


def checkout_cancel_node(state: AgentState) -> dict[str, Any]:
    _emit_progress(state, "processing")
    tenant_id = _current_user_id(state)
    case = state.get("termination_case")

    if not case:
        return {"answer": "当前没有进行中的退租单。"}

    try:
        checkout_cancel(tenant_id, case["id"])
        return {"answer": "退租已取消，本次不收取费用；租约已恢复生效。"}
    except JavaServiceError as exc:
        return {"answer": _map_java_error(exc)}