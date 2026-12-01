"""工程护栏单测：纯内存，不连 LLM / Java / 网络。

覆盖：
- 滑动窗口限流边界、匿名/登录双维度、开关
- 单请求 LLM 预算耗尽后触发降级
- call_llm 重试与失败透传
- RAG 鉴权缺失 token 返回 401
- 链路日志结构化写入
"""
import os
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent_service.guard.rate_limit import (
    SlidingWindowLimiter, LlmBudget, check_rate_limit,
    AUTHED_LIMITER, ANON_LIMITER,
)
from agent_service.guard.llm_gateway import (
    call_llm, set_budget, reset_budget, LLMBudgetExceeded,
)
from agent_service.guard import auth as auth_mod
from agent_service.guard import observability as obs_mod


# ==================== 滑动窗口限流 ====================

def test_limiter_allows_within_window():
    limiter = SlidingWindowLimiter(max_requests=3, window_seconds=60)
    now = 1000.0
    for i in range(3):
        d = limiter.check("u:1", now=now + i)
        assert d.allowed, f"第 {i+1} 次应放行"
        assert d.remaining == 2 - i
    assert limiter.check("u:1", now=now + 3).allowed is False


def test_limiter_sliding_window_expires_old_hits():
    limiter = SlidingWindowLimiter(max_requests=2, window_seconds=10)
    assert limiter.check("ip:1", now=100.0).allowed
    assert limiter.check("ip:1", now=101.0).allowed
    assert not limiter.check("ip:1", now=102.0).allowed
    # 超过窗口后最早的命中过期，重新放行
    assert limiter.check("ip:1", now=111.0).allowed


def test_limiter_retry_after_is_positive():
    limiter = SlidingWindowLimiter(max_requests=1, window_seconds=5)
    limiter.check("u:9", now=100.0)
    d = limiter.check("u:9", now=102.0)
    assert not d.allowed
    assert 1 <= d.retry_after <= 5


def test_limiter_keys_are_isolated():
    limiter = SlidingWindowLimiter(max_requests=1, window_seconds=60)
    assert limiter.check("u:1", now=100.0).allowed
    assert limiter.check("u:2", now=100.0).allowed  # 不同 key 互不干扰
    assert not limiter.check("u:1", now=100.0).allowed


def test_dual_dimension_authenticated_vs_anonymous(monkeypatch):
    AUTHED_LIMITER.reset()
    ANON_LIMITER.reset()
    monkeypatch.setattr("agent_service.guard.rate_limit.RATE_LIMIT_ENABLED", True)
    # 已登录额度更宽松
    authed = [check_rate_limit(user_key="42", client_ip="1.2.3.4") for _ in range(6)]
    assert all(d.allowed for d in authed)
    # 匿名 5 次后用尽
    anon = [check_rate_limit(user_key=None, client_ip="9.9.9.9").allowed for _ in range(6)]
    assert anon[:5] == [True] * 5
    assert anon[5] is False
    AUTHED_LIMITER.reset()
    ANON_LIMITER.reset()


# ==================== LLM 预算 ====================

def test_budget_exhaustion_triggers_degraded_step():
    budget = LlmBudget(max_calls=2)
    assert budget.try_consume("intent")
    assert budget.try_consume("persona")
    assert not budget.try_consume("extra")
    assert budget.degraded_steps == ["extra"]


def test_call_llm_raises_budget_exceeded_when_exhausted():
    budget = LlmBudget(max_calls=1)
    token = set_budget(budget)
    try:
        assert budget.try_consume("intent")
        client = MagicMock()
        with pytest.raises(LLMBudgetExceeded):
            call_llm("persona", client, model="x", messages=[])
        client.chat.completions.create.assert_not_called()  # 超预算不发请求
    finally:
        reset_budget(token)


def test_call_llm_success_no_retry():
    token = set_budget(LlmBudget(max_calls=5))
    try:
        client = MagicMock()
        client.chat.completions.create.return_value = "ok"
        result = call_llm("intent", client, model="x", messages=[])
        assert result == "ok"
        assert client.chat.completions.create.call_count == 1
    finally:
        reset_budget(token)


def test_call_llm_retries_then_succeeds(monkeypatch):
    monkeypatch.setattr("agent_service.guard.llm_gateway._env_int", lambda *a, **k: 2)
    monkeypatch.setattr("agent_service.guard.llm_gateway.time.sleep", lambda *_: None)
    token = set_budget(LlmBudget(max_calls=5))
    try:
        client = MagicMock()
        client.chat.completions.create.side_effect = [RuntimeError("boom"), "ok"]
        assert call_llm("intent", client, model="x", messages=[]) == "ok"
        assert client.chat.completions.create.call_count == 2
    finally:
        reset_budget(token)


def test_call_llm_raises_after_retries_exhausted(monkeypatch):
    monkeypatch.setattr("agent_service.guard.llm_gateway._env_int", lambda *a, **k: 1)
    monkeypatch.setattr("agent_service.guard.llm_gateway.time.sleep", lambda *_: None)
    token = set_budget(LlmBudget(max_calls=5))
    try:
        client = MagicMock()
        client.chat.completions.create.side_effect = RuntimeError("down")
        with pytest.raises(RuntimeError, match="down"):
            call_llm("intent", client, model="x", messages=[])
        assert client.chat.completions.create.call_count == 2
    finally:
        reset_budget(token)


# ==================== RAG 鉴权 ====================

def test_require_user_rejects_missing_token():
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as e:
        auth_mod.require_user(authorization=None)
    assert e.value.status_code == 401


def test_require_user_bypass_when_disabled(monkeypatch):
    monkeypatch.setenv("GUARD_RAG_AUTH_REQUIRED", "false")
    result = auth_mod.require_user(authorization=None)
    assert result["mode"] == "bypass"


def test_require_user_accepts_valid_token(monkeypatch):
    monkeypatch.setenv("GUARD_RAG_AUTH_REQUIRED", "true")
    monkeypatch.setattr(auth_mod, "get_current_user", lambda t: {"user_id": 7})
    result = auth_mod.require_user(authorization="Bearer abc123")
    assert result["user_id"] == 7


# ==================== 链路日志 ====================

def test_write_chat_trace_creates_jsonl(tmp_path, monkeypatch):
    monkeypatch.setattr(obs_mod, "_LOG_DIR", tmp_path)
    monkeypatch.setattr(obs_mod, "_ENABLED", True)
    obs_mod.write_chat_trace(
        session_id=3, user_id="7", scene="REPAIR", route="repair",
        message_len=20, answer_len=50, llm_calls=2, llm_max=8,
        degraded_steps=["extra"], elapsed_ms=1234, status="ok",
        retrieved=1, rerank_fallback=True,
    )
    log_path = obs_mod.trace_path()  # 按天命名：chat-trace-YYYYMMDD.jsonl
    assert log_path.exists()
    import json
    row = json.loads(log_path.read_text(encoding="utf-8").strip())
    assert row["kind"] == "chat_trace"
    assert row["route"] == "repair"
    assert row["llm_calls"] == 2
    assert row["degraded"] is True
    assert row["elapsed_ms"] == 1234


def test_log_event_never_raises_on_bad_path(monkeypatch):
    monkeypatch.setattr(obs_mod, "_LOG_DIR", Path("/nonexistent/definitely/no/path"))
    monkeypatch.setattr(obs_mod, "_ENABLED", True)
    obs_mod.log_event({"kind": "test"})  # 不应抛异常
