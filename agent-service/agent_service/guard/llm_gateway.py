"""统一 LLM 调用入口：重试 + 请求内预算 + 结构化日志。

改造前：llm.py 里 8 处 `_client.chat.completions.create(...)` 各自 try/except，
        没有重试、没有调用次数约束、失败无记录。
改造后：所有调用走 call_llm()，横切逻辑只写一遍；
        每个函数原有的 except 兜底原样保留 —— 行为不变，只是多了重试和记账。

预算机制用 ContextVar 传递：
- chat() 入口 new_budget() 并 set_budget()；
- 图在独立线程里执行，用 copy_context() 把同一个预算对象带进线程，跨线程共享计数；
- 一次请求内 LLM 调用超过 GUARD_LLM_MAX_CALLS（默认 8）时抛 LLMBudgetExceeded，
  被各函数现有 except 捕获 → 自动走规则兜底，不打断对话。
"""
from __future__ import annotations

import contextvars
import os
import time
from typing import Any, Optional

from .observability import log_event
from .rate_limit import LlmBudget

_current_budget: contextvars.ContextVar[Optional[LlmBudget]] = contextvars.ContextVar(
    "guard_llm_budget", default=None
)


def set_budget(budget: LlmBudget):
    return _current_budget.set(budget)


def reset_budget(token) -> None:
    _current_budget.reset(token)


def get_budget() -> Optional[LlmBudget]:
    return _current_budget.get()


class LLMBudgetExceeded(RuntimeError):
    """单次请求 LLM 调用预算耗尽；调用方按原逻辑走兜底。"""


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def call_llm(purpose: str, client: Any, *, max_retries: Optional[int] = None, **kwargs: Any) -> Any:
    """调用 LLM，带指数退避重试 + 预算计数 + 事件日志。

    - purpose: 语义标签（extract_intent / rewrite_query / persona_stream ...），用于日志和降级归因；
    - 返回原始 resp，由调用方解析（保持原职责边界）；
    - 重试耗尽后原样抛出，调用方原有 except 会返回各自的兜底值。

    注意 stream=True 时 create() 只建立流，迭代中的失败不在此处重试；
    但流式调用同样计入预算和日志，覆盖主要风险。
    """
    budget = get_budget()
    if budget is not None and not budget.try_consume(purpose):
        log_event({
            "kind": "llm_call", "purpose": purpose, "ok": False,
            "degraded": True, "reason": "budget_exceeded",
            "used": budget.used, "max": budget.max_calls,
        })
        raise LLMBudgetExceeded(
            f"LLM 调用预算耗尽 ({budget.used}/{budget.max_calls})，purpose={purpose}"
        )

    retries = _env_int("GUARD_LLM_RETRIES", 1) if max_retries is None else max(0, max_retries)
    last_exc: Optional[BaseException] = None

    for attempt in range(retries + 1):
        started = time.monotonic()
        try:
            resp = client.chat.completions.create(**kwargs)
            log_event({
                "kind": "llm_call", "purpose": purpose, "ok": True,
                "attempt": attempt, "ms": int((time.monotonic() - started) * 1000),
                "stream": bool(kwargs.get("stream")),
            })
            return resp
        except Exception as exc:
            last_exc = exc
            log_event({
                "kind": "llm_call", "purpose": purpose, "ok": False,
                "attempt": attempt, "ms": int((time.monotonic() - started) * 1000),
                "error": str(exc)[:200],
            })
            if attempt < retries:
                time.sleep(0.4 * (2 ** attempt))

    raise last_exc  # type: ignore[misc]
