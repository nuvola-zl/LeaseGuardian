"""进程内滑动窗口限流 + 单请求 LLM 调用预算。

为什么进程内而不是 Redis：
- 本项目是单机本地服务，没有多实例水平扩展；引入 Redis 只会增加部署负担，面试也不好圆。
- 目标不是抗高并发，而是防「同一个 token 无限刷 → LLM 账单爆炸」，这是 AI 应用特有的成本风险。

两个防线：
1. 请求级限流：按 token/用户维度，滑动窗口内最多 N 次 /chat 请求；
2. 请求内预算：一次 /chat 最多调 M 次 LLM，超过强制走规则兜底（不报错给用户）。

两个防线都有环境开关，默认开启但阈值宽松，避免误伤正常演示。
"""
from __future__ import annotations

import os
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Optional


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


# ---------- 防线 1：请求级滑动窗口 ----------

@dataclass(frozen=True)
class LimitDecision:
    allowed: bool
    remaining: int
    retry_after: int
    reason: str = ""


class SlidingWindowLimiter:
    """按 key 统计窗口内请求数；超限返回 429。线程安全。"""

    def __init__(self, max_requests: int, window_seconds: int):
        self.max_requests = max(1, max_requests)
        self.window_seconds = max(1, window_seconds)
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str, now: Optional[float] = None) -> LimitDecision:
        now = time.time() if now is None else now
        cutoff = now - self.window_seconds
        with self._lock:
            bucket = self._hits[key]
            # 清掉窗口外的旧点
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_requests:
                retry_after = max(1, int(bucket[0] + self.window_seconds - now) + 1)
                return LimitDecision(False, 0, retry_after, "rate_limited")
            bucket.append(now)
            remaining = self.max_requests - len(bucket)
            return LimitDecision(True, remaining, 0)

    def reset(self, key: Optional[str] = None) -> None:
        """测试用：清空指定 key 或全部。"""
        with self._lock:
            if key is None:
                self._hits.clear()
            else:
                self._hits.pop(key, None)


# 全局限流器：已登录按 user_id，匿名按 IP；匿名阈值更严
RATE_LIMIT_ENABLED = _env_bool("GUARD_RATE_LIMIT_ENABLED", True)
AUTHED_LIMITER = SlidingWindowLimiter(
    max_requests=_env_int("GUARD_RATE_AUTHED_MAX", 12),
    window_seconds=_env_int("GUARD_RATE_WINDOW_SEC", 60),
)
ANON_LIMITER = SlidingWindowLimiter(
    max_requests=_env_int("GUARD_RATE_ANON_MAX", 5),
    window_seconds=_env_int("GUARD_RATE_WINDOW_SEC", 60),
)


def check_rate_limit(*, user_key: Optional[str], client_ip: str) -> LimitDecision:
    """统一入口：有 user_key 走用户维度，否则走 IP 维度。"""
    if not RATE_LIMIT_ENABLED:
        return LimitDecision(True, 999, 0, "disabled")
    if user_key:
        decision = AUTHED_LIMITER.check(f"u:{user_key}")
        if decision.allowed:
            # 已登录也占一个 IP 槽，防止同一 IP 注册 N 个小号绕过
            ANON_LIMITER.check(f"ip:{client_ip}")
        return decision
    return ANON_LIMITER.check(f"ip:{client_ip}")


# ---------- 防线 2：单请求 LLM 调用预算 ----------

@dataclass
class LlmBudget:
    """一次 /chat 请求的 LLM 调用额度。超额不报错，交给调用方走兜底。"""
    max_calls: int
    used: int = 0
    degraded_steps: list[str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.degraded_steps is None:
            self.degraded_steps = []

    def try_consume(self, purpose: str) -> bool:
        if self.used >= self.max_calls:
            self.degraded_steps.append(purpose)
            return False
        self.used += 1
        return True


def new_budget() -> LlmBudget:
    return LlmBudget(max_calls=_env_int("GUARD_LLM_MAX_CALLS", 8))
