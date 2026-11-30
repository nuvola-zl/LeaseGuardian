# verify_step1.py
from agent_service.graph import route_after_understand

fake_state = {"message": "测试", "route": "llm瞎编的路由", "checkout_intent": None}
result = route_after_understand(fake_state)
assert result == "chat", f"FAIL: 应降级到 chat，实际 {result}"
print("PASS: 未知路由已降级到 chat")