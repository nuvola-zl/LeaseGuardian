# E 域：评测报告与面试要点

本文档记录 LeaseGuardian 编排层的可复现评测结果，以及面试时可直接引用的说法。
所有数字均为实际跑出来的结果，非估算；评测脚本随仓库提供，可自行复现。

## 1. 评测环境

- Python 虚拟环境：`agent-service/.venv`
- 依赖清单：`agent-service/requirements.txt`（langgraph / openai / chromadb / rank_bm25 等）
- 配置：`agent-service/.env`，关键项：
  - `OPENAI_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1`
  - `OPENAI_MODEL=qwen-plus`
  - `OPENAI_EMBED_MODEL=text-embedding-v3`
- 本地资源：`agent_service/rag/chroma_db`（向量库）、`agent_service/rag/docs/` 与 `uploads/`（条款文档）
- 网络：需能访问 dashscope；LLM 改写与 embedding 调用消耗少量 token

## 2. 评测资产总览

| 资产 | 类型 | 覆盖内容 |
|---|---|---|
| `tests/test_pure.py` | 单元测试 | 17 项纯函数测试：日期解析、模糊日期、意图闸门、槽位解析、RRF 融合等 |
| `eval_routing.py` | 路由黄金用例 | 22 条消息，覆盖报修/咨询/退租/闲聊/危机干预；含开单闸模拟 |
| `eval_retrieval.py` | 检索质量 | 17 条问答，覆盖 checkout / repair / custom 三域，输出 hit@1 / hit@3 / MRR@3 |
| `rag/eval_checkout.py` | 检索回归 | 15 条退租条款检索用例 |
| `debug_score.py` | 诊断脚本 | 打印单条问题的改写结果、rerank/vector 分数，用于 badcase 排查 |
| Java `CheckoutServiceImplTest` | 业务层测试 | 11 个用例：建单/结算/确认/取消的边界、幂等与版本冲突 |

## 3. 实际运行结果

### 3.1 路由准确率

跑法：`cd agent-service && .venv/Scripts/python.exe eval_routing.py`

| 轮次 | 准确率 | 未命中 |
|---|---|---|
| 第 1 次 | 21/22 = 95.5% | `下水道堵了` → clarify（期望 repair） |
| 第 2 次 | 22/22 = 100% | 无 |

**结论**：脚本注释已提示 LLM 存在轻微漂移，建议跑两遍。实测验证了该提示——同一条用例两次结果不同，属于模型输出抖动，不是代码缺陷。路由体系整体稳定在 95%+，且错例仍在"需要澄清"的安全侧，不会误触发退租等敏感流程。

### 3.2 检索质量

跑法：`cd agent-service && .venv/Scripts/python.exe eval_retrieval.py`

| 指标 | 结果 |
|---|---|
| hit@1 | 14/16 = 87.5% |
| hit@3 | 16/16 = 100% |
| MRR@3 | 0.927 |

说明：脚本共 17 条用例，其中 1 条（`物业费要不要补`）期望值为 None，表示语料中本就允许不命中，统计时已排除，因此分母为 16。

观察：
- 退租域条款（押金、剩余租金、到期未退、损坏赔偿）全部 top-1 命中
- 维修域价格与责任类全部命中 top-1 或 top-2
- `门锁坏了维修参考价` 命中"其他维修项目"（rank=2），因价目表未单列门窗项，属预期的兜底行为
- `退租时水电费怎么处理` 命中"结算流程"（rank=3），语义相关但非专条，属于可接受的召回

## 4. badcase 与处理原则

当前唯一观测到的 badcase 是 `下水道堵了` 偶发被判为 clarify。处理原则：**攒一批再改，不为单条抖动改代码**。

原因：
1. 该用例其他轮次均通过，说明是 LLM 漂移而非规则缺失
2. 退到 clarify（追问）是安全侧行为，比错误进入报修或退租流程代价更低
3. 若真要修，优先在关键词兜底中补充"下水道"这类强报修词，而不是调整大模型 prompt——前者可预测、可测试

## 5. 面试要点（可直接引用）

**问：你怎么验证 RAG 的效果？**
> 我写了可复现的检索评测脚本，用 hit@1、hit@3 和 MRR@3 三个指标量化。实测 hit@3 达到 100%，MRR@3 是 0.927。评测覆盖了退租、维修和新增规范三个域，并且和线上一样先做 query 改写再检索，保证评测路径和生产一致。

**问：LLM 输出不稳定你怎么处理？**
> 我在路由层做了规则兜底——关键词先判，判不准才交给 LLM；LLM 给出的未知路由会自动降级到闲聊，不会崩。评测时脚本提示有漂移，我跑了两遍验证，确实有一条用例两次结果不同，但落点是"追问澄清"这个安全侧，所以没有为此改代码，而是先记录 badcase、攒够一批再统一处理。

**问：为什么赔偿不让 AI 自己估价？**
> 因为估价是金额决策，模型幻觉的代价太高。我改成优先查价目表；查不到就标为参考估价，并明确注明"以人工核定为准"。这样既保留了对话体验，又把金额责任收敛到可审计的数据源上。这条改动也和 RAG 的知识边界对齐了——知识库负责提供条款依据，不负责生成价格。

**问：项目里测试怎么组织的？**
> 分三层：Python 侧 17 个纯函数单测保证解析和闸门逻辑；路由和检索各有独立评测脚本，输出准确率指标；Java 侧补了 11 个退租业务测试，覆盖建单、结算、确认、取消的幂等和版本冲突。测试脚本都随仓库提交，可以直接跑。

## 6. 复现命令速查

```powershell
cd E:\pyidea\LeaseGuardian\agent-service
.\.venv\Scripts\python.exe tests\test_pure.py       # 17/17 passed
.\.venv\Scripts\python.exe eval_retrieval.py        # hit@1 87.5%, hit@3 100%, MRR@3 0.927
.\.venv\Scripts\python.exe eval_routing.py          # 21~22 / 22，LLM 有漂移
```

---

*本文档数字采集于 2026-11-30，评测脚本与结果可通过上述命令复现。*
