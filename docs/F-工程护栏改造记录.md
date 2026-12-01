# F - 工程护栏改造记录（2026-12-01）

> 本文记录工程护栏的改造清单与验证结果。代码位于 `agent-service/agent_service/guard/`。

## 一、解决了什么

改造前 LeaseGuardian 是「功能完整但工程裸奔」：

| 问题 | 风险 | 改造 |
|---|---|---|
| `/chat` 无限流，一次对话调 3~5 次 LLM | 同一个 token 无限刷 → DashScope 账单爆炸 | 双维度滑动窗口 + 单请求 LLM 预算 |
| `/rag/upload`、`/rag/files`、`/rag/delete` 无鉴权 | 任何人可上传/删除知识库文档 | 复用 Java `/auth/me` 校验 token |
| LLM 调用散落 8 处，各自 try/except | 无重试、无调用记账、失败无记录 | 统一 `call_llm()`：重试 + 预算 + 事件日志 |
| 一次对话黑盒，出问题无法复盘 | 缺少可追溯的观测数据 | JSONL 链路日志（路由/命中/降级/耗时） |
| `message` 无长度上限 | 超长输入直接换算成 token 成本 | 413 拦截，上限 2000 字 |

## 二、改了哪些文件

**新增 `guard/` 包（4 个模块）：**
- `rate_limit.py` — 滑动窗口限流（`SlidingWindowLimiter`）+ 双维度入口 `check_rate_limit` + `LlmBudget`
- `llm_gateway.py` — `call_llm()` 统一入口：重试/预算/日志；预算用 ContextVar 跨线程传递
- `observability.py` — `write_chat_trace()` 写 JSONL（按天分文件，失败绝不抛异常）
- `auth.py` — `require_user` FastAPI 依赖，校验 RAG 管理接口

**修改：**
- `llm.py` — 8 处 `_client.chat.completions.create(...)` → `call_llm(purpose, _client, ...)`；各函数原有异常兜底逻辑保留
- `main.py` — `/chat`、`/repair` 加限流；RAG 三接口加鉴权；输入长度校验；SSE 收口写链路日志；`copy_context()` 把预算带进图线程
- `.env.example` — 新增 8 个开关（都有默认值，不配也能跑）
- `.gitignore` — 运行期日志不入库
- `requirements-dev.txt` — pytest 测试依赖（新增）
- `tests/test_guard.py`、`tests/smoke_guard_http.py` — 单测 + 端到端冒烟

**未纳入本次改造范围**：
- `rag/core.py` 的 embedding 调用 `_embed()` —— 向量化不属于对话调用预算，且知识库上传会触发，若纳入预算会被误伤。
- 图编排四模块、评测脚本。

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
3. **回归测试**：`python tests/test_pure.py` → **17/17 passed**
4. **端到端冒烟**：`python tests/smoke_guard_http.py` → 全部通过
   - `/health` 200
   - `/rag/files` 无 token **401**
   - `/chat` 超长输入 **413**
   - `/chat` 正常 SSE → `event: done`，链路日志落盘一行
   - 匿名第 3 次请求 **429**（`Retry-After: 60`）

5. **并发压测（零 token）**：`python tests/stress_guard.py` → **3/3 PASS**
   - 做法：只把最底层 `OpenAI client.chat.completions.create` 换成假实现；guard 层（限流/预算/重试/事件日志/`copy_context` 跨线程）全走真实代码。假 client 被调用 228 次，**真实大模型调用 0 次 → token 消耗 0**。
   - 场景 A 匿名限流：并发 20，配额 5/min → 5 成功 + 15 个 429，无其他异常。
   - 场景 B 跨线程预算 + 日志完整性：并发 50 全成功，avg 177ms / p95 203ms；新增 250 行日志（50 `chat_trace` + 200 `llm_call`），**JSON 串行 0 行**；每条 trace 的 `llm_calls=4`，证明 `copy_context` 把预算正确带进了图线程（否则会记成 0）。
   - 场景 C 预算上限：单请求连打 9 次，第 9 次被 `LLMBudgetExceeded` 拦截并记录降级步骤，前 8 次正常。
   - 结果数据与人读报告已归拢到项目根目录 `护栏压测/`（`README.md` 导航 + `压测报告.md` + `data/stress_guard_result.json`）；压测日志跑完已清理。

## 五、待办

1. **未使用 Redis 分布式限流**：当前是单机服务，进程内实现足够。若将来多实例部署，可将 `SlidingWindowLimiter` 替换为 Redis 版本，接口不变。
2. **未做真实大模型端到端压测**：已用假 client 完成护栏层并发压测（见第四节第 5 条）。压生产吞吐需接入真实 LLM 并产生相应成本，按需进行。
3. **链路日志为本地 JSONL**：适合单机复盘；生产环境宜接入集中式日志系统。
