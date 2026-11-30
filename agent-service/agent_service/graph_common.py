import re
import datetime
from typing import Any, Optional, TypedDict


class AgentState(TypedDict):
    message: str
    answer: str

    token: Optional[str]
    user_context: Optional[dict[str, Any]]

    route: str
    identity_status: str
    identity_error: Optional[str]
    history_text: Optional[str]
    last_ticket_id: Optional[int]
    pending_repair: Optional[str]

    description: Optional[str]
    request_id: Optional[str]

    scene: Optional[str]
    last_route: Optional[str]
    resume_hint: bool
    skip_persona: bool
    last_assistant: Optional[str]
    persona: Optional[str]
    progress: Optional[Any]
    ticket: Optional[dict[str, Any]]
    tickets: Optional[list[dict[str, Any]]]

    checkout_intent: Optional[str]
    move_out_date: Optional[str]
    damage_items: list[dict[str, Any]]
    confirm_signal: bool
    cancel_signal: bool
    side_question: Optional[str]

    active_lease: Optional[dict[str, Any]]
    termination_case: Optional[dict[str, Any]]
    missing_slots: list[str]
    checkout_detail: Optional[dict[str, Any]]
    checkout_error: Optional[str]
    checkout_next: str


LOCATION_WORDS = ("厨房", "卫生间", "浴室", "卧室", "客厅", "阳台", "门口", "门锁", "窗户", "水龙头", "灯泡", "空调")

REPAIR_STRONG_WORDS = ("水龙头", "漏水", "灯泡", "门锁", "空调", "马桶", "下水道", "热水器")

DATE_RE = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})|(\d{4})年(\d{1,2})月(\d{1,2})[日号]?")

TICKET_STATUS_CN = {
    "REGISTERED": "已登记，等待处理",
    "PROCESSING": "处理中",
    "DONE": "已完成",
    "CANCELLED": "已取消",
}
GREETING_WORDS = ("你好", "您好", "hi", "hello", "在吗", "在么", "嗨",
                  "早上好", "晚上好", "中午好", "下午好")
INTRO_TEXT = (
    "我是寓见，你的智能租务管家～水管漏了帮你报修，要搬家帮你办退租，"
    "押金结算算得明明白白。今天想办点什么？"
)
DISTRESS_WORDS = ("自杀", "想死", "轻生", "不想活", "活不下去", "伤害自己", "自残", "解脱")


def _extract_date(message: str) -> Optional[str]:
    m = DATE_RE.search(message)
    if not m:
        return None
    if m.group(1):
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return f"{int(m.group(4)):04d}-{int(m.group(5)):02d}-{int(m.group(6)):02d}"


def _infer_fuzzy_date(message: str, today: Optional[datetime.date] = None) -> Optional[str]:
    """模糊日期推断：取'最近的未来'。识别不了返回 None，走原追问逻辑。"""
    today = today or datetime.date.today()
    text = message.strip()

    m3 = re.search(r"(\d{4})年(\d{1,2})月(\d{1,2})[日号]?", text)
    if m3:
        return f"{int(m3.group(1)):04d}-{int(m3.group(2)):02d}-{int(m3.group(3)):02d}"

    m2 = re.search(r"(\d{1,2})月(\d{1,2})[日号]?", text)
    if m2:
        mo, d = int(m2.group(1)), int(m2.group(2))
        try:
            cand = datetime.date(today.year, mo, d)
            if cand <= today:
                cand = datetime.date(today.year + 1, mo, d)
            return cand.isoformat()
        except ValueError:
            return None

    m1 = re.search(r"(\d{1,2})[日号]", text)
    if m1:
        d = int(m1.group(1))
        try:
            cand = datetime.date(today.year, today.month, d)
            if cand <= today:
                mo = today.month + 1
                y = today.year
                if mo == 13:
                    y, mo = y + 1, 1
                cand = datetime.date(y, mo, d)
            return cand.isoformat()
        except ValueError:
            return None

    return None


def _is_greeting(message: str) -> bool:
    return len(message) <= 12 and any(w in message.lower() for w in GREETING_WORDS)


def cget(d: dict, *names: str, default=None):
    """双兼容读取：Java 全局 SNAKE_CASE，本地代码历史上用过 camelCase，都认。"""
    for n in names:
        if isinstance(d, dict) and d.get(n) is not None:
            return d[n]
    return default


def _emit_progress(state: dict, step: str) -> None:
    q = state.get("progress")
    if q is not None:
        q.put({"type": "status", "step": step})


def _split_kv(segment: str) -> Optional[tuple[str, str]]:
    segment = segment.strip()
    if not segment:
        return None
    for sep in ("=", ":", "："):
        if sep in segment:
            key, value = segment.split(sep, 1)
            if key.strip():
                return key.strip(), value.strip()
    return None


def _parse_pairs(body: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for segment in body.replace("；", ";").split(";"):
        kv = _split_kv(segment)
        if kv:
            result[kv[0].strip().lower()] = kv[1].strip()
    return result


def _clean_body(message: str, prefix_len: int) -> str:
    body = message.strip()[prefix_len:].strip()
    if body.startswith((":", "：")):
        body = body[1:].strip()
    return body


def parse_repair_command(message: str) -> Optional[dict[str, Any]]:
    if not message or not message.strip().startswith("报修"):
        return None
    pairs = _parse_pairs(_clean_body(message, 2))
    description = pairs.get("description") or pairs.get("desc") or pairs.get("问题") or pairs.get("描述")
    request_id = pairs.get("request_id") or pairs.get("request") or pairs.get("幂等号")
    if not description:
        return None
    return {"description": description, "request_id": request_id or None}


def parse_query_command(message: str) -> bool:
    if not message:
        return False
    text = message.strip()
    if text.startswith("查工单"):
        return True
    # 问工单进度类：提到"工单"且带进度词
    return ("工单" in text) and any(w in text for w in ("怎么样", "进度", "到哪", "如何", "状态"))


def needs_clarify(description: Optional[str]) -> bool:
    if not description or not description.strip():
        return True
    desc = description.strip()
    if len(desc) < 4:
        return True
    return not any(word in desc for word in LOCATION_WORDS)


def _current_user_id(state: AgentState) -> int:
    return int(state["user_context"]["user_id"])


def _money(value: Any) -> str:
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return "0.00"