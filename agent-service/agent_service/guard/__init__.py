"""工程护栏层（guard）。

只做横切关注点，不碰业务编排：
- rate_limit : 进程内滑动窗口限流（防刷 token / 控 LLM 成本）
- llm_gateway: 统一 LLM 调用（重试 + 预算 + 日志）
- observability: 对话链路 JSONL 日志
- auth       : 管理接口鉴权依赖

设计原则：全部可开关、可降级，失败不阻塞主对话链路。
"""
