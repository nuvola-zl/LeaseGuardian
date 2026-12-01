# F - 工程护栏改造记录（2026-12-01）

> 这是**改造清单 + 验证记录**，记的是「改了什么文件、怎么配、怎么验」，与「理解手册」不同。
> 所有代码在 `agent-service/agent_service/guard/`，业务逻辑（graph 四模块）**一行未动**。

## 一、解决了什么

改造前 LeaseGuardian 是「功能完整但工程裸奔」：

| 问题 | 风险 | 改造 |
|---|---|---|
| `/chat` 无限流，一次对话调 3~5 次 LLM | 同一个 token 无限刷 → DashScope 账单爆炸 | 双维度滑动窗口 + 单请求 LLM 预算 |
| `/rag/upload`、`/rag/files`、`/rag/delete` 无鉴权 | 任何人可上传/删除知识库文档 | 复用 Java `/auth/me` 校验 token |
| LLM 调用散落 8 处，各自 try/except | 无重试、无调用记账、失败无记录 | 统一 `call_llm()`：重试 + 预算 + 事件日志 |
| 一次对话黑盒，出问题无法复盘 | 面试问「怎么观测 AI 应用」答不上 | JSONL 链路日志（路由/命中/降级/耗时） |
| `message` 无长度上限 | 超长输入直接换算成 token 成本 | 413 拦截，上限 2000 字 |

## 二、改了哪些文件

**新增 `guard/` 包（4 个模块）：**
- `rate_limit.py` — 滑动窗口限流（`SlidingWindowLimiter`）+ 双维度入口 `check_rate_limit` + `LlmBudget`
- `llm_gateway.py` — `call_llm()` 统一入口：重试/预算/日志；预算用 ContextVar 跨线程传递
- `observability.py` — `write_chat_trace()` 写 JSONL（按天分文件，失败绝不抛异常）
- `auth.py` — `require_user` FastAPI 依赖，校验 RAG 管理接口

**修改：**
- `llm.py` — 8 处 `_client.chat.completions.create(...)` → `call_llm(purpose, _client, ...)`；**每个函数原有 except 兜底原样保留**，行为不变
- `main.py` — `/chat`、`/repair` 加限流；RAG 三接口加鉴权；输入长度校验；SSE 收口写链路日志；`copy_context()` 把预算带进图线程
- `.env.example` — 新增 8 个开关（都有默认值，不配也能跑）
- `.gitignore` — 运行期日志不入库
- `requirements-dev.txt` — pytest 测试依赖（新增）
- `tests/test_guard.py`、`tests/smoke_guard_http.py` — 单测 + 端到端冒烟

**没改的（有意）**：
- `rag/core.py` 的 embedding 调用 `_embed()` —— 向量化不属于「对话调用预算」，且知识库上传会触发，若纳入预算会被误伤。
- 图编排四模块、评测脚本 —— 完全未动。

## 三、配置开关（`agent-service/.env`）

| 变量 | 默认 | 作用 |
|---|---|---|
| `GUARD_RATE_LIMIT_ENABLED` | true | 总开关 |
| `GUARD_RATE_AUTHED_MAX` | 12 | 已登录用户每分钟请求数 |
| `GUARD_RATE_ANON_MAX` | 5 | 匿名用户每分钟请求数（更严） |
| `GUARD_RATE_WINDOW_SEC` | 60 | 滑动窗口秒数 |
| `GUARD_LLM_MAX_CALLS` | 8 | 单次对话最多 LLM 调用数，超出走规则兜底 |
| `GUARD_LLM_RETRIES` | 1 | LLM 失败重试次数（0.4s 指数退避） |
| `GUARD_MAX_MESSAGE_LEN` | 2000 | 输入长度上限 |
| `GUARD_RAG_AUTH_REQUIRED` | true | RAG 管理接口是否要 token（关掉仅本地排查用） |
| `GUARD_TRACE_ENABLED` | true | 是否写链路日志 |

## 四、验证记录（全部实跑）

1. **语法检查**：`py_compile` 全部 guard 模块 + llm.py + main.py → 通过
2. **新增单测**：`pytest tests/test_guard.py -q` → **15 passed**（限流边界、滑动窗口过期、双维度隔离、预算耗尽、重试成功/耗尽、鉴权 401/bypass、JSONL 落盘）
3. **回归测试**：`python tests/test_pure.py` → **17/17 passed**（原有逻辑零回归）
4. **端到端冒烟**：`python tests/smoke_guard_http.py` → 全部通过
   - `/health` 200
   - `/rag/files` 无 token **401**
   - `/chat` 超长输入 **413**
   - `/chat` 正常 SSE → `event: done`，链路日志落盘一行
   - 匿名第 3 次请求 **429**（`Retry-After: 60`）

## 五、面试怎么讲（3 句话版本）

> 「AI 应用最容易被忽略的是成本和观测。我给对话服务加了两道防线：进程内滑动窗口限流按用户/匿名双维度控请求频率；单次请求内还有 LLM 调用预算，超了自动降级到规则兜底，不会因为上游抖动把账单打爆。LLM 调用统一收口到一层，带指数退避重试和结构化事件日志；每次对话落一条 JSONL，记录路由、命中条款、LLM 调用次数和是否降级——出了问题能复盘，也能拿数据做评测。」

## 六、待办（刻意没做）

1. **没上 Redis 分布式限流**：当前是单机服务，进程内够用；上 Redis 需引入部署依赖，面试反而不好圆。若将来多实例，把 `SlidingWindowLimiter` 换成 Redis 版本即可，接口不变。
2. **没给 `/chat` 做真实压测**：可以复用 ShareShelf 那套 JMeter 方法论，验证「限流生效 + 降级生效 + 无级联失败」。这是下一步可选动作。
3. **链路日志是本地 JSONL**：够单机复盘；生产环境应接日志系统。
