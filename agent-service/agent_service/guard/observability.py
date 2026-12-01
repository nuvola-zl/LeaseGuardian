"""对话链路可观测性：本地 JSONL 结构化日志。

为什么不用日志框架/ELK：单机项目，目标是「能回答面试追问」——
一次对话的路由、命中条款、LLM 调用次数、是否降级、耗时，都要能查得到。

设计约束：
1. 写日志失败绝不抛异常，绝不影响主对话；
2. 按天分文件，避免单文件无限增长；
3. 线程安全（/chat 在独立线程里跑图）。
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

_LOG_DIR = Path(__file__).resolve().parents[1] / "logs"
_LOG_DIR.mkdir(parents=True, exist_ok=True)
_ENABLED = os.getenv("GUARD_TRACE_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")
_write_lock = threading.Lock()


def _today_path() -> Path:
    return _LOG_DIR / f"chat-trace-{datetime.now().strftime('%Y%m%d')}.jsonl"


def log_event(event: dict[str, Any]) -> None:
    """追加一条 JSON 事件。任何异常都吞掉——可观测性不能拖垮业务。"""
    if not _ENABLED:
        return
    row = {"ts": datetime.now().isoformat(timespec="milliseconds"), **event}
    try:
        line = json.dumps(row, ensure_ascii=False) + "\n"
        with _write_lock:
            with open(_today_path(), "a", encoding="utf-8") as f:
                f.write(line)
    except Exception:
        pass


def write_chat_trace(
    *,
    session_id: Any,
    user_id: Any,
    scene: str,
    route: str,
    message_len: int,
    answer_len: int,
    llm_calls: int,
    llm_max: int,
    degraded_steps: list[str],
    elapsed_ms: int,
    status: str,
    error: str = "",
    retrieved: int = 0,
    rerank_fallback: bool = False,
) -> None:
    """一次 /chat 请求收口写一条完整链路记录。"""
    log_event({
        "kind": "chat_trace",
        "session_id": str(session_id) if session_id is not None else None,
        "user_id": user_id,
        "scene": scene,
        "route": route,
        "message_len": message_len,
        "answer_len": answer_len,
        "llm_calls": llm_calls,
        "llm_max": llm_max,
        "degraded": bool(degraded_steps),
        "degraded_steps": degraded_steps,
        "elapsed_ms": elapsed_ms,
        "status": status,
        "error": error[:300],
        "retrieved": retrieved,
        "rerank_fallback": rerank_fallback,
    })


def trace_path() -> Path:
    return _today_path()
