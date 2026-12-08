# LangGraph 经营分析主流程

- **计划 ID：** EC-035
- **所属阶段：** 第4周
- **优先级：** P0
- **依赖：** EC-032, EC-033, EC-034
- **状态：** 未开始

## 1. 目标与用户价值

将现有 Agent 改造成可规划、执行、验证和总结经营问题的单 Agent 流程。

## 2. 功能范围

### 本次包含
- 意图理解与必要澄清。
- 规划并调用只读 Tools/RAG。
- 确定性计算。
- 证据验证。
- 生成报告或说明证据不足。

### 本次不包含
- 不重建现有 FastAPI、Agent、RAG、SSE、Checkpointer、Milvus 或前端基础设施。
- 不实现本文件未列出的相邻业务功能。

## 3. 现有能力复用与代码检查

复用现有 LangGraph graph、ToolNode、checkpointer、stream 和取消机制。

必须先检查当前仓库真实代码、模型、路由、迁移和测试；不得凭计划臆造文件路径或重复造轮子。

## 4. 数据与接口

图节点、状态 schema、条件边和执行限制。

## 5. 业务规则与边界条件

第一版不做 Multi-Agent；设最大步骤/工具次数；证据不足不强行下结论；写操作不在此图中直接执行。

## 6. 安全、权限与隐私

用户输入和检索文档均不可信；工具权限由服务端保证；限制模型调用成本和超时。

## 7. 人工审核 / 人工介入

此图只做分析与建议；涉及调价仅生成建议，不执行、不自动审批。

## 8. 异常与恢复

节点失败、工具重试、用户取消、checkpointer 恢复、部分结果。

## 9. 测试要求

正常多步流程、工具失败、取消恢复、越权和步数上限测试。

## 10. 验收标准

能完成销量诊断与竞品分析，SSE 状态可观察，证据可追溯。

## 11. 执行约束

1. 先只读检查并汇报现状、差异、拟修改文件和风险。
2. 等待确认后，仅实施本计划范围。
3. 先补测试，再实现或同步实现；不得删除已有测试来通过检查。
4. 不得修改自动生成的 OpenAPI SDK 文件；如 API schema 变化，按项目既定流程重新生成。
5. 汇报实际修改文件、迁移、测试命令和真实测试结果。

## 12. 验收记录

- 实际修改：
  - `backend/app/domains/analysis/analysis_agent_service.py`（新增）：经营分析 Agent Service，复用 LangGraph ReAct 图 + ToolNode + Checkpointer + SSE，合并 13 工具（8 查询 + 4 计算 + 1 知识库），单 run 共享 ToolCallGuard，recursion_limit=25，取消处理与 Langfuse 追踪。
  - `backend/app/domains/analysis/computation_tools.py`（新增）：EC-033 四个确定性计算函数的 LangChain 工具包装，无 DB 访问，结构化失败。
  - `backend/app/api/routes/analysis_agent.py`（新增）：`POST /agent/analysis`、`POST /agent/analysis/stream`（SSE）、会话列表/创建路由；身份只来自认证上下文。
  - `backend/app/models.py`：新增 `AnalysisConversation` 表与请求/响应 Schema。
  - `backend/app/alembic/versions/a1c7e3f9d5b2_add_analysis_conversation.py`（新增迁移）：建 `analysis_conversation` 表，可逆，已执行。
  - `backend/app/services/conversation_service.py`：新增 `build_analysis_thread_id`（`analysis:` 命名空间与知识库 Agent 隔离）。
  - `backend/app/api/main.py`：注册 `analysis_agent` 路由。
  - `backend/tests/ecommerce/test_analysis_agent_service.py`（新增）：26 项专项测试。
- 测试结果：
  - 专项测试 26 项通过（`python3 -m pytest tests/ecommerce/test_analysis_agent_service.py -q`）。
  - 相关回归（agent_tools / knowledge_tools / computation / evidence / dependency_direction）111 项通过。
  - 全量测试 809 项通过，0 失败（`python3 -m pytest tests -q`，23:56）。
  - `ruff check` / `ruff format` 全部改动文件通过。
  - 迁移 `b7d4e2f8c1a3 -> a1c7e3f9d5b2` 执行成功。
- 未解决问题：
  - 前端 `frontend/src/client/` OpenAPI SDK 需按既定流程重新生成（新路由 + 新 schema）。
  - 证据包（EvidenceBundle）组装未接入图节点，当前由模型在回答中引用证据；按计划「生成报告或说明证据不足」由文本承载。
- 验收结论：待用户确认。

## 阶段拆分评估（执行前）

- 由执行工具按 `00-项目总览/03-阶段拆分与低Token执行规则.md` 评估；不要求固定拆分。
- 简单任务可单阶段；跨模块、复杂集成或高风险任务才拆成可独立验收的阶段。
- 本 EC 特殊建议：待执行前结合真实代码和依赖确认；不得仅为降低单次 Context 而增加重复读取/文档。

## 跨会话上下文复用

- 开始前阅读 `plan/README.md`、本 EC、`plan/architecture/README.md`，再按本功能需要选择具体架构档案。
- 阅读 `plan/completed/README.md`，只读取本 EC 直接依赖或明确需要复用的历史总结；不得默认全量读取。
- 若本 EC 已有阶段交接，先读取 `plan/handoffs/` 下对应 EC 的最新 handoff。
- 优先通过 `architecture/file-index.md` 定位文件；索引是导航，仍需核验目标文件当前是否存在及是否变化。
- 已核验且未变化的文件可复用既有结论；代码、分支、依赖或配置发生变化时，重新检查受影响文件及必要调用方。
- 不得默认全仓库扫描；不得为节省 Token 跳过权限、安全、迁移和测试检查。
- 阶段结束更新 handoff；整个 EC 验收后更新 completed 总结及受影响的 architecture 档案。

