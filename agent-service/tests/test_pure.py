# -*- coding: utf-8 -*-
"""
纯函数测试（A3）：不联网、不调 LLM、零 token，改完代码随手跑。
考的是"算盘层"零件：日期推断 / 命令解析 / 融合排序 / 文档切分 /
会话状态合并 / 历史注入 / 结算格式化 / router 决策表 / 开单闸 / 咨询闸门。
跑法（在 agent-service 目录下，二选一）：
    python tests/test_pure.py
    python -m pytest tests/test_pure.py -q
"""
import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent_service import main as main_mod
from agent_service import graph as graph_mod
from agent_service.rag import core as core_mod


# ---------------- 日期推断 ----------------

def test_extract_date():
    assert graph_mod._extract_date("搬离日是2026-03-15") == "2026-03-15"
    assert graph_mod._extract_date("2026年3月5日搬") == "2026-03-05"
    assert graph_mod._extract_date("没有日期") is None


def test_infer_fuzzy_date():
    today = datetime.date(2026, 6, 10)
    assert graph_mod._infer_fuzzy_date("3月15日搬", today) == "2027-03-15"
    assert graph_mod._infer_fuzzy_date("12月1日", today) == "2026-12-01"
    assert graph_mod._infer_fuzzy_date("15日", today) == "2026-06-15"
    assert graph_mod._infer_fuzzy_date("5日", today) == "2026-07-05"
    assert graph_mod._infer_fuzzy_date("2026年3月5日", today) == "2026-03-05"
    assert graph_mod._infer_fuzzy_date("2月30日", today) is None


# ---------------- 命令解析与追问判断 ----------------

def test_parse_repair_command():
    r = graph_mod.parse_repair_command("报修：description=厨房水龙头漏水；request_id=r1")
    assert r == {"description": "厨房水龙头漏水", "request_id": "r1"}
    r2 = graph_mod.parse_repair_command("报修：问题=卫生间灯泡坏了")
    assert r2 and r2["description"] == "卫生间灯泡坏了" and r2["request_id"] is None
    assert graph_mod.parse_repair_command("报修：厨房水龙头漏水") is None
    assert graph_mod.parse_repair_command("我要报修水龙头") is None


def test_parse_query_command():
    assert graph_mod.parse_query_command("查工单") is True
    assert graph_mod.parse_query_command("帮我查工单") is False
    assert graph_mod.parse_query_command("我的工单怎么样了") is True   # 进度词扩展
    assert graph_mod.parse_query_command("今天天气") is False


def test_needs_clarify():
    assert graph_mod.needs_clarify("") is True
    assert graph_mod.needs_clarify("灯") is True
    assert graph_mod.needs_clarify("有个东西坏了") is True
    assert graph_mod.needs_clarify("厨房水龙头漏水") is False


# ---------------- 咨询闸门（换岗后仍在，仅 LLM 缺席时顶班） ----------------

def test_consult_gates():
    assert graph_mod.is_repair_consult("水龙头维修多少钱") is True
    assert graph_mod.is_repair_consult("押金怎么退") is False
    assert graph_mod.is_policy_consult("楼道能不能堆杂物") is True
    assert graph_mod.is_policy_consult("你怎么这么笨") is False   # 闲聊词护栏
    assert graph_mod.is_policy_consult("厨房水龙头漏水怎么办") is False  # 强报修词优先


# ---------------- RRF 融合 ----------------

def test_rrf_fuse():
    l1 = [{"id": "a"}, {"id": "b"}]
    l2 = [{"id": "b"}, {"id": "c"}]
    ranked = core_mod._rrf_fuse([l1, l2])
    assert ranked[0]["id"] == "b"
    assert "rrf_score" in ranked[0]
    assert core_mod._rrf_fuse([]) == []
    assert core_mod._rrf_fuse([[], []]) == []


# ---------------- 文档切分（含幽灵块防回归） ----------------

def test_parse_markdown_to_docs():
    md = "# 书名\n\n## 第一条 责任\n人为损坏租客承担\n## 第二条\n自然老化房东承担"
    docs = core_mod.parse_markdown_to_docs(md, domain="repair", doc_id="policy")
    assert len(docs) == 2                      # 书名幽灵块不再产生
    assert docs[0]["metadata"]["title"] == "第一条 责任"
    assert "人为损坏租客承担" in docs[0]["text"]
    assert all("# 书名" not in d["text"] for d in docs)
    one = core_mod.parse_markdown_to_docs("只有一段没有标题", domain="custom", doc_id="f")
    assert len(one) == 1
    dup = core_mod.parse_markdown_to_docs("## 甲\nx\n## 甲\ny", domain="custom", doc_id="f")
    assert len(dup) == 2 and dup[0]["id"] != dup[1]["id"]


# ---------------- 会话状态与历史注入 ----------------

def test_normalize_scene():
    assert main_mod._normalize_scene(None) == "REPAIR"
    assert main_mod._normalize_scene("checkout") == "CHECKOUT"
    assert main_mod._normalize_scene("乱写的") == "REPAIR"


def test_parse_and_merge_state():
    assert main_mod._parse_state_json(None) == {}
    assert main_mod._parse_state_json('{"a": 1}') == {"a": 1}
    assert main_mod._parse_state_json("坏json") == {}
    existing = {"checkout": {"case": 1}, "common": {"last_route": "CHECKOUT"}}
    patch = {"repair": {"last_ticket_id": 9}, "common": {"summary": "s"}}
    merged = main_mod._merge_state(existing, patch)
    assert merged["checkout"]["case"] == 1
    assert merged["repair"]["last_ticket_id"] == 9
    assert merged["common"]["last_route"] == "CHECKOUT" and merged["common"]["summary"] == "s"


def test_build_history_text_skip():
    msgs = [
        {"role": "USER", "content": "最早的问题一"},
        {"role": "ASSISTANT", "content": "最早的回答一"},
        {"role": "USER", "content": "最近的问题二"},
        {"role": "ASSISTANT", "content": "最近的回答二"},
    ]
    full = main_mod._build_history_text(msgs, summary=None, limit=8, skip=0)
    assert "最早的问题一" in full and "最近的问题二" in full
    skipped = main_mod._build_history_text(msgs, summary="早摘要", limit=8, skip=2)
    assert "早摘要" in skipped
    assert "最早的问题一" not in skipped
    assert "最近的问题二" in skipped
    assert main_mod._build_history_text([], summary=None) is None


# ---------------- 结算格式化 ----------------

def test_money_and_settlement_detail():
    assert graph_mod._money("12.3") == "12.30"
    assert graph_mod._money(None) == "0.00"
    assert graph_mod._format_settlement_detail({"bill": None}) == "结算明细还没生成。"
    detail = {
        "checkoutCase": {"hasPendingDamage": True},
        "bill": {"amount": 700.00},
        "billItems": [
            {"itemCode": "DEPOSIT_REFUND", "itemName": "押金退还", "direction": "REFUND", "amount": 1600},
            {"itemCode": "DAMAGE_COMPENSATION", "itemName": "损坏赔偿扣减", "direction": "RECEIVABLE", "amount": 900},
        ],
        "damageItems": [],
    }
    text = graph_mod._format_settlement_detail(detail)
    assert "+ 押金退还: 1600.00" in text
    assert "- 损坏赔偿扣减: 900.00" in text
    assert "应退总额: 700.00" in text
    assert "待人工核定" in text


# ---------------- checkout router 决策表 ----------------

def _router_state(**kw):
    base = {
        "termination_case": None,
        "checkout_intent": None,
        "active_lease": {"status": "ACTIVE"},
        "move_out_date": None,
        "damage_items": [],
        "confirm_signal": False,
        "cancel_signal": False,
        "side_question": None,
        "message": "",
        "last_assistant": "",
    }
    base.update(kw)
    return base


def test_router_expired_lease():
    out = graph_mod.checkout_router_node(_router_state(
        active_lease={"status": "EXPIRED"}))
    assert out["checkout_next"] == "answer" and "已到期" in out["answer"]


def test_router_order_gate_blocks_start():
    # 开单闸：LLM 判 apply，但用户没说明词 → 降级咨询
    out = graph_mod.checkout_router_node(_router_state(
        checkout_intent="checkout_apply", message="押金怎么退"))
    assert out["checkout_next"] == "consult"


def test_router_explicit_apply_starts():
    out = graph_mod.checkout_router_node(_router_state(
        checkout_intent="checkout_apply", message="我要退租"))
    assert out["checkout_next"] == "start"


def test_router_cancel_beats_everything():
    case = {"id": 1, "status": "APPLYING", "move_out_date": "2026-08-15"}
    out = graph_mod.checkout_router_node(_router_state(
        termination_case=case, checkout_intent="checkout_apply",
        move_out_date="2026-08-15", cancel_signal=True, message="我要退租"))
    assert out["checkout_next"] == "cancel"


def test_router_confirm_gate():
    case = {"id": 1, "status": "AWAITING_CONFIRM", "settlement_version": 3}
    # AI 刚问过 → "好的"放行
    out = graph_mod.checkout_router_node(_router_state(
        termination_case=case, checkout_intent="checkout_confirm", confirm_signal=True,
        message="好的", last_assistant="您确认退租吗？"))
    assert out["checkout_next"] == "confirm"
    # 没说也没问 → 反问
    out2 = graph_mod.checkout_router_node(_router_state(
        termination_case=case, checkout_intent="checkout_confirm", confirm_signal=True,
        message="好的", last_assistant="您要继续吗？"))
    assert out2["checkout_next"] == "answer"


# ---------------- 简易运行器 ----------------

def _run_all():
    fns = [v for k, v in sorted(globals().items())
           if k.startswith("test_") and callable(v)]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"[PASS] {fn.__name__}")
        except AssertionError as exc:
            failed += 1
            print(f"[FAIL] {fn.__name__}: {exc}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"[ERROR] {fn.__name__}: {type(exc).__name__}: {exc}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run_all())