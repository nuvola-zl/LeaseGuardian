"""端到端冒烟：起真实 FastAPI + TestClient，mock 掉 LLM/Java，验证护栏整条链路。

不连 DashScope、不连 Java，只用 in-process HTTP：
1) /health 正常
2) /rag/files 无 token → 401
3) /chat 超长输入 → 413
4) /chat 连续请求超匿名配额 → 429
5) /chat 正常请求 → SSE done，且链路日志落盘一行
"""
import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# 必须在 import main 之前设置环境，避免真实调用
os.environ["GUARD_RAG_AUTH_REQUIRED"] = "true"
os.environ["GUARD_RATE_LIMIT_ENABLED"] = "true"
os.environ["GUARD_RATE_ANON_MAX"] = "2"
os.environ["GUARD_TRACE_ENABLED"] = "true"
os.environ.setdefault("OPENAI_BASE_URL", "https://example.invalid/v1")
os.environ.setdefault("OPENAI_API_KEY", "dummy")
os.environ.setdefault("OPENAI_MODEL", "dummy")

from fastapi.testclient import TestClient

from agent_service.guard.rate_limit import AUTHED_LIMITER, ANON_LIMITER
from agent_service.guard import observability as obs_mod

AUTHED_LIMITER.reset()
ANON_LIMITER.reset()

with patch("agent_service.main.get_current_user", side_effect=ValueError("no token")), \
     patch("agent_service.main._ensure_chat_session", return_value=None), \
     patch("agent_service.main.agent_graph") as mock_graph:

    # 让图直接返回 final，跳过真实编排
    mock_graph.invoke.return_value = {
        "answer": "这是一条测试回复",
        "route": "chat",
        "checkout_detail": None,
    }

    from agent_service.main import app
    client = TestClient(app)

    print("[1] /health")
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"
    print("    OK 200")

    print("[2] /rag/files 无 token 应 401")
    r = client.get("/rag/files")
    assert r.status_code == 401, r.text
    print("    OK 401")

    print("[3] /chat 超长输入应 413")
    r = client.post("/chat", json={"message": "x" * 3000})
    assert r.status_code == 413, r.text
    print("    OK 413")

    print("[4] /chat 正常请求 → SSE done")
    before = obs_mod.trace_path().read_text(encoding="utf-8").count("\n") if obs_mod.trace_path().exists() else 0
    r = client.post("/chat", json={"message": "你好"})
    assert r.status_code == 200, r.text
    assert "event: done" in r.text, r.text[:300]
    assert "这是一条测试回复" in r.text
    print("    OK 200 + SSE done")

    print("[5] 链路日志落盘一行")
    after = obs_mod.trace_path().read_text(encoding="utf-8").count("\n")
    assert after == before + 1, f"日志应新增 1 行，实际 {before} -> {after}"
    last = obs_mod.trace_path().read_text(encoding="utf-8").strip().splitlines()[-1]
    row = json.loads(last)
    assert row["status"] == "ok" and row["answer_len"] > 0
    print(f"    OK status={row['status']} route={row['route']} llm_calls={row['llm_calls']}")

    print("[6] 匿名第 3 次请求应 429（配额=2）")
    r2 = client.post("/chat", json={"message": "你好"})
    assert r2.status_code == 200, r2.text
    r3 = client.post("/chat", json={"message": "你好"})
    assert r3.status_code == 429, f"期望 429，实际 {r3.status_code}: {r3.text}"
    print(f"    OK 429 Retry-After={r3.headers.get('Retry-After')}")

print("\nSMOKE ALL PASSED")
