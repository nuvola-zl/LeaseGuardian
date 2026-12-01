# 护栏压测目录导航

LeaseGuardian 工程护栏的并发压测产物。核心特点：**零 token 消耗**——底层大模型 client 换成假实现，但 guard 层全部走真实代码。

## 目录结构

| 路径 | 说明 |
|---|---|
| `压测报告.md` | 压测报告：方法、三场景结果与结论 |
| `data/stress_guard_result.json` | 机器可读的原始结果数据（脚本每次运行覆盖） |
| `logs/` | 预留：如需保留某次运行日志可放这里（当前链路日志跑完已清理，避免污染仓库） |
| `../agent-service/tests/stress_guard.py` | 压测脚本本体（依赖 agent-service 的 venv 与包结构，故不挪到本目录） |

## 跑法

在 `agent-service` 目录下：

```powershell
.\.venv\Scripts\python.exe tests\stress_guard.py
```

脚本会把结果写到本目录 `data/stress_guard_result.json`，并在控制台打印逐场景判定。

## 一句话结论

三场景全 PASS：匿名限流 5 成功 + 15 个 429；并发 50 全成功且日志零串行、每条 `llm_calls=4`；单请求第 9 次 LLM 调用被预算拦截。**真实大模型调用 0 次，token 消耗 0**。
