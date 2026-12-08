# EC-035 交接记录 · LangGraph 经营分析主流程

**日期：** 2026-12-08  
**阶段：** Phase 1（单阶段实施，实施中）  
**状态：** 代码完成，809 项全量测试通过，等待用户验收

---

## 已完成工作

### 新建文件

| 文件 | 说明 |
|---|---|
| `backend/app/domains/analysis/computation_tools.py` | EC-033 四个确定性计算函数的 LangChain 工具包装，无 DB，共享 ToolCallGuard |
| `backend/app/domains/analysis/analysis_agent_service.py` | 经营分析 Agent Service；13 工具、recursion_limit=25、SSE、取消处理、改进的 _trim_history |
| `backend/app/api/routes/analysis_agent.py` | 路由：非流式 + SSE 流式 + 会话 CRUD；同步 Session 按请求创建 |
| `backend/app/alembic/versions/a1c7e3f9d5b2_add_analysis_conversation.py` | 迁移：建 `analysis_conversation` 表，可逆，已执行 |
| `backend/tests/ecommerce/test_analysis_agent_service.py` | 26 项专项测试，全通过 |

### 修改文件

| 文件 | 变更 |
|---|---|
| `backend/app/models.py` | 新增 `AnalysisConversation` 表与 Schema |
| `backend/app/services/conversation_service.py` | 新增 `build_analysis_thread_id` |
| `backend/app/api/main.py` | 注册 `analysis_agent` 路由 |
| `plan/architecture/file-index.md` | 追加 EC-034/035 条目 |

### 历史裁剪改进（2026-12-08）

`_trim_history` 在验收过程中按用户反馈补齐了五个问题：

1. **tool_call 配对校验**：截断后逐条扫描，每个 `ToolMessage` 必须有对应 `AIMessage.tool_calls` 条目（按 `tool_call_id` 匹配），孤立的连同前置 `AIMessage` 一起丢弃。
2. **history 为空兜底**：裁剪后若列表为空，记录 warning 提示模型只会看到 system prompt。
3. **异常兜底**：`call_model` 节点把 `_trim_history` 包在 `try/except` 里，出错时 fallback 到完整历史继续执行。
4. **动态模型预算**：引入 `HistoryBudget` dataclass 和 `_MODEL_BUDGETS` 配置表，按模型 ID 查预算，未命中回退 default；不再依赖模块级固定常量。
5. **裁剪可观测**：每次裁剪记录 `history_trim thread=... before=条数/字符 after=条数/字符 dropped=N`。

---

## 测试状态

| 范围 | 结果 |
|---|---|
| `test_analysis_agent_service.py`（26 项） | ✅ 通过 |
| 相关回归（agent_tools / knowledge / computation / evidence / dependency）111 项 | ✅ 通过 |
| 全量套件 809 项 | ✅ 通过，0 失败 |
| `ruff check` / `ruff format` 全部改动文件 | ✅ 通过 |
| 迁移 `a1c7e3f9d5b2` | ✅ 已执行 |

---

## 未解决问题

1. **OpenAPI SDK**：新路由和 schema 已就绪，前端 `frontend/src/client/` 需按项目流程重新生成，本次未手工编辑。
2. **证据包接入**：`build_evidence_bundle`（EC-033）暂未接入图节点，当前由模型在文本回答中引用证据。计划文件范围未明确要求图内自动组装，视后续迭代决定。

---

## 设计决策记录

### interrupt / 人工确认节点

**决策：当前不加 interrupt，留待写操作工具 EC 实施时一并设计。**

背景：EC-035 计划明确"涉及调价仅生成建议，不执行、不自动审批"，当前工具层全部只读，不存在"执行前需要用户确认"的场景。interrupt 没有实际触发点。

未来写操作工具（调价、促销发布等）接入时，建议在 `tools_condition` 之后加一个 `review_node`：
- 检测 `tool_calls` 里有无写操作工具名；
- 有则 `interrupt_before` 暂停图，等待前端 `Command(resume={"approved": True})`；
- 只读工具直接走 `ToolNode` 不暂停。

Checkpointer 保证暂停期间状态写入 PostgreSQL，断连重连后状态不丢。interrupt 节点位置、确认 schema 和前端交互作为独立 EC 一起定义。

### 摘要记忆（Summarization Memory）

**决策：当前不加摘要，保持直接裁剪，等真实裁剪事件出现后再评估。**

摘要需要在每次触发裁剪时额外调用一次 LLM，延迟和成本翻倍。经营分析对话通常较短，`MAX_HISTORY_MESSAGES=40` 对绝大多数用户够用。已通过裁剪日志（`history_trim dropped=N`）提供可观测性，可据此判断是否需要引入摘要。

---

## 下一步（若跨会话恢复）

1. 用户验收后生成正式完成总结并更新 `plan/completed/README.md`。
2. 重新生成前端 OpenAPI SDK。
