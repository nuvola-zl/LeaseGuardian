# -*- coding: utf-8 -*-
"""工程护栏并发压测（零 token）。

原理：只把最底层的 OpenAI client.chat.completions.create 换成假实现，
      guard 层的限流 / 预算记账 / 重试 / 事件日志 / copy_context 跨线程传递
      全部走真实代码；agent_graph.invoke 也换成假图，但假图内部真的调用
      call_llm()，所以预算计数和链路日志是真实的。

覆盖三个验证点：
1. 限流准确性：匿名 IP 配额 5/min，并发 20 个请求 → 5 成功 + 15 个 429
2. 预算跨线程：每个成功请求消耗 4 次 LLM，chat_trace 里 llm_calls 必须=4
               （若为 0 说明 copy_context 没把预算带进图线程）
3. 日志完整性：高并发下 JSONL 无串行、无丢记录，记录数与成功请求数一致

跑法（在 agent-service 目录下）：
    .venv/Scripts/python.exe tests/stress_guard.py

token 消耗：0（假 client 拦截全部大模型请求）。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from types import SimpleNamespace

# 必须在 import app 之前设置，否则模块级全局对象已按默认值建好
os.environ["GUARD_RATE_LIMIT_ENABLED"] = "true"
os.environ["GUARD_RATE_ANON_MAX"] = "5"
os.environ["GUARD_RATE_WINDOW_SEC"] = "60"
os.environ["GUARD_LLM_MAX_CALLS"] = "8"
os.environ["GUARD_TRACE_ENABLED"] = "true"

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent))

from fastapi import HTTPException  # noqa: E402
from fastapi.responses import StreamingResponse  # noqa: E402

from agent_service import main  # noqa: E402
from agent_service.guard import observability, rate_limit  # noqa: E402
from agent_service.guard.llm_gateway import call_llm  # noqa: E402

# ---------------- 假 LLM client（零 token 的关键） ----------------

CALLS = Counter()          # 统计假 client 被调了几次（证明拦截生效）
_calls_lock = __import__("threading").Lock()


class _FakeResp:
    def __init__(self, content: str):
        self.choices = [SimpleNamespace(message=SimpleNamespace(content=content))]


class _FakeChunk:
    def __init__(self, content: str):
        self.choices = [SimpleNamespace(delta=SimpleNamespace(content=content))]


class _FakeStream:
    def __iter__(self):
        for part in ("这是", "流式", "假回答"):
            yield _FakeChunk(part)


class _FakeCompletions:
    def create(self, *, model=None, messages=None, stream=False, **kwargs):
        with _calls_lock:
            CALLS["fake_create"] += 1
        if stream:
            return _FakeStream()
        return _FakeResp("压测假回答：这条回复没有消耗任何 token。")


class _FakeLLMClient:
    chat = SimpleNamespace(completions=_FakeCompletions())


FAKE_CLIENT = _FakeLLMClient()

# ---------------- 假图：内部真调 call_llm，验证预算跨线程 ----------------

class FakeGraph:
    """模拟一次 /chat 消耗 4 次 LLM，但请求全部打在假 client 上。"""

    PURPOSE_SEQUENCE = ("extract_intent", "rewrite_query", "chat_once", "persona_stream")

    def invoke(self, state):
        for purpose in self.PURPOSE_SEQUENCE:
            if purpose == "persona_stream":
                for _ in call_llm(purpose, FAKE_CLIENT, model="fake", messages=[], stream=True):
                    pass
            else:
                call_llm(purpose, FAKE_CLIENT, model="fake", messages=[])
        return {
            "answer": "压测假回答：这条回复没有消耗任何 token。",
            "route": "chat",
            "checkout_detail": {},
        }


# ---------------- 工具 ----------------

def _drain(resp):
    """消费 SSE 流，触发 SSE 收口处的链路日志写入。

    StreamingResponse.body_iterator 是 async generator，压测在线程池里跑，
    每个线程各自 asyncio.run 一个事件循环来消费。
    """
    if isinstance(resp, StreamingResponse):
        async def consume():
            async for _ in resp.body_iterator:
                pass
        asyncio.run(consume())


def _one_chat(i: int, ip: str = "203.0.113.10"):
    """不带 token → 匿名 IP 维度限流；不触发任何 Java 会话调用。"""
    req = main.ChatRequest(message="水龙头漏水怎么办", scene="REPAIR")
    request = SimpleNamespace(client=SimpleNamespace(host=ip), headers={})
    t0 = time.monotonic()
    try:
        resp = main.chat(req, request, None)
        _drain(resp)
        return ("ok", int((time.monotonic() - t0) * 1000), "")
    except HTTPException as exc:
        return (f"http_{exc.status_code}", int((time.monotonic() - t0) * 1000), str(exc.detail))
    except Exception as exc:  # 兜住图线程以外的异常，压测不中断
        return ("error", int((time.monotonic() - t0) * 1000), repr(exc)[:120])


def _run_batch(n: int, workers: int, ip: str = "203.0.113.10"):
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_one_chat, i, ip) for i in range(n)]
        results = [f.result() for f in as_completed(futures)]
    elapsed_ms = int((time.monotonic() - started) * 1000)
    return results, elapsed_ms


def _read_log():
    path = observability.trace_path()
    if not path.exists():
        return [], path
    return path.read_text(encoding="utf-8").splitlines(), path


def _parse_trace_rows(lines):
    rows, bad = [], 0
    for line in lines:
        try:
            obj = json.loads(line)
            rows.append(obj)
        except Exception:
            bad += 1
    return rows, bad


def _pct(values, p):
    if not values:
        return 0
    s = sorted(values)
    return s[min(len(s) - 1, int(len(s) * p))]


def _section(title):
    print("\n" + "=" * 72)
    print(title)
    print("=" * 72)


# ---------------- 主流程 ----------------

def main_stress():
    _section("LeaseGuardian 工程护栏并发压测（零 token）")
    print("说明：底层 LLM client 已替换为假实现；guard 层全部走真实代码。")
    print("      token 消耗 = 0，不会产生任何真实大模型调用。\n")

    original_graph = main.agent_graph
    main.agent_graph = FakeGraph()
    rate_limit.ANON_LIMITER.reset()

    baseline, log_path = _read_log()
    baseline_n = len(baseline)
    print(f"链路日志：{log_path}")
    print(f"起始行数：{baseline_n}\n")

    report = {"token_consumed": 0, "scenarios": []}

    try:
        # ---- 场景 A：匿名限流准确性 ----
        _section("场景 A：匿名 IP 限流（配额 5/min，并发 20）")
        results, elapsed = _run_batch(n=20, workers=20)
        counts = Counter(r[0] for r in results)
        ok = counts.get("ok", 0)
        limited = counts.get("http_429", 0)
        other = {k: v for k, v in counts.items() if k not in ("ok", "http_429")}
        print(f"总请求 20 | 成功 {ok} | 429 {limited} | 其他 {other or '无'}")
        print(f"耗时 {elapsed}ms | QPS ≈ {20 / (elapsed / 1000):.1f}")
        a_pass = ok == 5 and limited == 15 and not other
        print(f"判定：{'PASS' if a_pass else 'FAIL'}（期望 5 成功 + 15 个 429）")
        report["scenarios"].append({
            "name": "匿名限流准确性", "total": 20, "ok": ok, "429": limited,
            "other": other, "elapsed_ms": elapsed, "pass": a_pass,
        })

        # ---- 场景 B：预算跨线程 + 日志完整性 ----
        _section("场景 B：并发下预算跨线程与日志完整性（并发 50）")
        rate_limit.ANON_LIMITER.reset()
        rate_limit.ANON_LIMITER.max_requests = 200  # 临时调高，让 50 个都进图
        baseline_n_b = len(_read_log()[0])

        results_b, elapsed_b = _run_batch(n=50, workers=50)
        counts_b = Counter(r[0] for r in results_b)
        ok_b = counts_b.get("ok", 0)
        latencies = [r[1] for r in results_b if r[0] == "ok"]
        print(f"总请求 50 | 成功 {ok_b} | 其他 {dict(counts_b) if ok_b != 50 else '无'}")
        if latencies:
            print(f"成功请求延迟：avg {sum(latencies)//len(latencies)}ms | "
                  f"p50 {_pct(latencies, .5)}ms | p95 {_pct(latencies, .95)}ms | "
                  f"max {max(latencies)}ms")
        print(f"耗时 {elapsed_b}ms | QPS ≈ {50 / (elapsed_b / 1000):.1f}")

        # 只取本场景新增的日志行
        lines_b, _ = _read_log()
        new_lines = lines_b[baseline_n_b:]
        trace_rows, bad_lines = _parse_trace_rows(new_lines)
        chat_traces = [r for r in trace_rows if r.get("kind") == "chat_trace"]
        llm_events = [r for r in trace_rows if r.get("kind") == "llm_call"]
        llm_calls_dist = Counter(r.get("llm_calls") for r in chat_traces)
        statuses = Counter(r.get("status") for r in chat_traces)
        degraded = sum(1 for r in chat_traces if r.get("degraded"))

        print(f"\n新增日志行 {len(new_lines)} | chat_trace {len(chat_traces)} | "
              f"llm_call {len(llm_events)} | 解析失败/串行 {bad_lines}")
        print(f"每条 trace 的 llm_calls 分布：{dict(llm_calls_dist)}")
        print(f"trace 状态：{dict(statuses)} | 降级请求数：{degraded}")

        b_pass = (
            ok_b == 50
            and bad_lines == 0
            and len(chat_traces) == 50
            and llm_calls_dist.get(4) == 50   # 预算成功跨线程传递的关键证据
            and statuses.get("ok") == 50
        )
        print(f"判定：{'PASS' if b_pass else 'FAIL'}（期望 50 成功、日志无串行、"
              f"每条 llm_calls=4）")

        # 预算耗尽不报错验证：单请求内连打 9 次（> 8 次预算）
        _section("场景 C：单请求预算上限（第 9 次 LLM 调用被拦截）")
        from agent_service.guard.llm_gateway import LLMBudgetExceeded, set_budget, reset_budget
        from agent_service.guard.rate_limit import new_budget
        budget = new_budget()
        token_ctx = set_budget(budget)
        blocked_purpose = None
        try:
            for i in range(9):
                call_llm(f"probe_{i}", FAKE_CLIENT, model="fake", messages=[])
        except LLMBudgetExceeded:
            blocked_purpose = budget.degraded_steps[-1] if budget.degraded_steps else "unknown"
        finally:
            reset_budget(token_ctx)
        print(f"预算上限 {budget.max_calls} | 实际成功 {budget.used} | "
              f"被拦截 purpose：{blocked_purpose}")
        c_pass = budget.used == 8 and blocked_purpose is not None
        print(f"判定：{'PASS' if c_pass else 'FAIL'}（期望第 9 次被拦截且记录降级步骤）")

        report["scenarios"].append({
            "name": "预算跨线程与日志完整性", "total": 50, "ok": ok_b,
            "latency_avg_ms": sum(latencies)//len(latencies) if latencies else 0,
            "latency_p95_ms": _pct(latencies, .95), "elapsed_ms": elapsed_b,
            "chat_traces": len(chat_traces), "llm_events": len(llm_events),
            "bad_lines": bad_lines, "llm_calls_dist": dict(llm_calls_dist),
            "statuses": dict(statuses), "pass": b_pass,
        })
        report["scenarios"].append({
            "name": "单请求预算上限", "max": budget.max_calls, "used": budget.used,
            "blocked_purpose": blocked_purpose, "pass": c_pass,
        })

    finally:
        main.agent_graph = original_graph
        rate_limit.ANON_LIMITER.max_requests = 5
        rate_limit.ANON_LIMITER.reset()

    # ---- 汇总 ----
    _section("汇总")
    print(f"假 client 被调用 {CALLS['fake_create']} 次（全部为假请求）")
    print("真实大模型调用 0 次 → token 消耗 0")
    all_pass = all(s["pass"] for s in report["scenarios"])
    print(f"总体判定：{'全部 PASS' if all_pass else '存在 FAIL'}")
    out_dir = _HERE.parent.parent / "护栏压测" / "data"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "stress_guard_result.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"结果已写入：{out}")
    return 0 if all_pass else 1


if __name__ == "__main__":
    sys.exit(main_stress())
