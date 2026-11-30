# -*- coding: utf-8 -*-
"""
检索质量评测：输出 hit@1 / hit@3 / MRR@3，一个文件直接跑。
跑法（在 agent-service 目录下）：python eval_retrieval.py
覆盖 checkout / repair / custom（换血后新文档）三个域。
"""
from agent_service.llm import rewrite_query
from agent_service.tools.checkout_rag import retrieve_checkout_clauses
from agent_service.rag.repair_rag import retrieve_repair_clauses

TOP_K = 3

# (问题, 域, 期望条款号或 None=允许不命中)
CASES = [
    # checkout 域（老条款）
    ("退租押金怎么算？", "checkout", "CLAUSE-DEPOSIT"),
    ("住不满一个月租金退吗", "checkout", "CLAUSE-UNUSED-RENT"),
    ("租期到了没退租会怎样", "checkout", "CLAUSE-EXPIRED"),
    ("浴缸裂了要赔吗", "checkout", "CLAUSE-DAMAGE"),
    ("退租时水电费怎么处理", "checkout", "CLAUSE-UTILITY"),
    ("我不想租了想反悔", "checkout", "CLAUSE-CANCEL"),
    ("物业费要不要补", "checkout", None),
    # repair 域
    ("水龙头维修多少钱", "repair", "水龙头维修"),
    ("浴缸维修参考价", "repair", "浴缸维修"),
    ("马桶堵了修一下价格", "repair", "马桶维修"),
    ("电路故障维修费用", "repair", "电路维修"),
    ("人为损坏谁承担维修费", "repair", "人为损坏责任"),
    ("自然老化归谁负责", "repair", "自然老化责任"),
    ("门锁坏了维修参考价", "repair", "门窗维修"),
    # custom 域（换血后新文档）
    ("楼道能堆杂物吗", "checkout", "楼道与公共区域"),
    ("物业费谁出", "checkout", "物业费"),
    ("电动车能在楼道充电吗", "checkout", "消防安全"),
]


def retrieve(query: str, domain: str):
    q = rewrite_query(query)   # 与生产一致：先改写再检索
    if domain == "checkout":
        return retrieve_checkout_clauses(q, top_k=TOP_K)
    return retrieve_repair_clauses(q, top_k=TOP_K)


def main() -> None:
    required = [c for c in CASES if c[2] is not None]
    hit1 = hit3 = mrr_sum = 0
    for q, domain, expect in CASES:
        hits = retrieve(q, domain)
        # 前缀匹配：条款号可能带标题后缀（如 CLAUSE-DEPOSIT-押金退还），期望写 CLAUSE-DEPOSIT 即可命中
        rank = next((i + 1 for i, h in enumerate(hits)
                     if expect and str(h.get("clause_no", "")).startswith(expect)), None)
        ok1 = rank == 1
        ok3 = rank is not None
        hit1 += int(ok1)
        hit3 += int(ok3)
        mrr_sum += (1.0 / rank) if rank else 0.0
        mark = "OK " if ok3 else "MISS"
        print(f"{mark} q={q!r} top={hits[0].get('clause_no') if hits else None} expect={expect} rank={rank}")

    n = len(required)
    print(f"\n命中数: hit@1 = {hit1}/{n} ({hit1 / n:.1%}), hit@{TOP_K} = {hit3}/{n} ({hit3 / n:.1%}), "
          f"MRR@{TOP_K} = {mrr_sum / n:.3f}")


if __name__ == "__main__":
    main()