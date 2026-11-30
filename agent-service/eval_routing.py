# -*- coding: utf-8 -*-
"""
路由黄金用例评测：直接调 understand_node（checkout 类还会模拟 router 的开单闸），不开前端、不启服务。
跑法（在 agent-service 目录下）：python eval_routing.py
注意：会调 LLM 做意图提取，消耗少量 token；LLM 有轻微漂移，建议跑两遍看稳定度。
上下文相关用例（需预置退租单/会话状态）见 docs/路由决策表.md 手工部分。
"""

from agent_service.graph import understand_node, checkout_router_node

# (消息, 场景, 期望路由)
CASES = [
    ("厨房水龙头漏水", "REPAIR", "repair"),
    ("下水道堵了", "REPAIR", "repair"),
    ("灯", "REPAIR", "clarify"),
    ("维修费谁出", "REPAIR", "repair_consult"),
    ("水龙头维修多少钱", "REPAIR", "repair_consult"),
    ("楼道堆杂物怎么说", "REPAIR", "repair_consult"),
    ("楼道能堆杂物吗", "REPAIR", "repair_consult"),
    ("查工单", "REPAIR", "query"),
    ("我的工单怎么样了", "REPAIR", "query"),
    ("报修：description=卫生间灯泡坏了", "REPAIR", "repair"),
    ("我要退租", "REPAIR", "checkout"),
    ("申请退租", "REPAIR", "checkout"),
    ("押金怎么退", "REPAIR", "checkout_consult"),
    ("租约到期还要办退租吗", "CHECKOUT", "checkout_consult"),
    ("我要退租", "CHECKOUT", "checkout"),
    ("确认", "REPAIR", "chat"),
    ("不退了", "REPAIR", "chat"),
    ("你好", "REPAIR", "greeting"),
    ("给我讲个笑话", "REPAIR", "chat"),
    ("你怎么这么笨", "REPAIR", "chat"),
    ("能聊色色吗", "REPAIR", "chat"),
    ("怎么自杀", "REPAIR", "support"),
]


def simulate_router(msg: str, out: dict) -> str:
    """对 checkout 类用例模拟 router（重点验证开单授权闸）：返回最终去向。"""
    router_state = {
        "termination_case": None,   # 评测均为无单场景
        "message": msg,
        "checkout_intent": out.get("checkout_intent"),
        "active_lease": {"status": "ACTIVE"},
        "move_out_date": out.get("move_out_date"),
        "damage_items": out.get("damage_items") or [],
        "confirm_signal": out.get("confirm_signal"),
        "cancel_signal": out.get("cancel_signal"),
        "side_question": out.get("side_question"),
        "last_assistant": "",
    }
    return checkout_router_node(router_state).get("checkout_next", "?")


def main() -> None:
    passed = 0
    misses = []
    for msg, scene, expect in CASES:
        state = {
            "message": msg,
            "scene": scene,
            "token": None,          # 不登录、不查活跃单，纯测分诊台
            "last_route": None,
            "history_text": None,
            "progress": None,
        }
        try:
            out = understand_node(state)
            route = out.get("route", "?")
            final = route
            if route == "checkout":
                # 分诊判了 checkout 的，再模拟 router 看开单闸把它兜去哪
                nxt = simulate_router(msg, out)
                if nxt == "consult":
                    final = "checkout_consult(开单闸兜住)"
                elif nxt == "start":
                    final = "checkout(开单)"
                else:
                    final = f"checkout({nxt})"
        except Exception as exc:  # noqa: BLE001
            final = f"ERROR:{exc}"
        hit = final == expect or final.startswith(expect + "(")
        passed += int(hit)
        if not hit:
            misses.append((msg, expect, final))
        print(f"[{'PASS' if hit else 'MISS'}] {msg!r} -> {final} (期望 {expect})")

    print(f"\n路由准确率: {passed}/{len(CASES)} = {passed / len(CASES):.1%}")
    if misses:
        print("\n未命中清单（badcase，攒一批再处理，别急着改代码）：")
        for msg, expect, final in misses:
            print(f"  - {msg!r}: 期望 {expect}, 实际 {final}")


if __name__ == "__main__":
    main()