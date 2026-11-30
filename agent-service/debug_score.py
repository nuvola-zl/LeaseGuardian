# -*- coding: utf-8 -*-
"""诊断用：复刻咨询节点的真实检索路径，打印每条候选的分数。
跑法：python debug_score.py   （想换问题就改下面 RAW 那一行）
"""
from agent_service.llm import rewrite_query
from agent_service.tools.checkout_rag import retrieve_checkout_clauses

RAW = "押金怎么退"


def main() -> None:
    q = rewrite_query(RAW)
    print(f"原始问题: {RAW}")
    print(f"LLM 改写后: {q}\n")
    hits = retrieve_checkout_clauses(q, top_k=3)
    if not hits:
        print("（一条都没捞到）")
        return
    for i, h in enumerate(hits, 1):
        rs = h.get("rerank_score")
        flag = " [降级模式]" if h.get("rerank_fallback") else ""
        print(f"#{i} {h['clause_no']}{flag}")
        print(f"   rerank_score={rs}  vector_score={h.get('vector_score')}")
        print(f"   文本: {h['text'][:70].replace(chr(10), ' ')}")
    print("\n及格线: rerank 正常时 ≥0.3 才答；降级模式 vector ≥0.55 才答")


if __name__ == "__main__":
    main()