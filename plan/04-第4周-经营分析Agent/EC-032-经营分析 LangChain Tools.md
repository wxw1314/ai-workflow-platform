# 经营分析 LangChain Tools

- **计划 ID：** EC-032
- **所属阶段：** 第4周
- **优先级：** P0
- **依赖：** EC-031, EC-030
- **状态：** 已完成（2026-12-07 验收）

## 1. 目标与用户价值

把有限业务查询能力暴露给 Agent，支持动态选择工具。

## 2. 功能范围

### 本次包含
- 注册 query_products、query_product_sales、compare_sales_periods、query_inventory、query_promotions、query_competitors、query_competitor_snapshots、compare_competitor_prices。
- 强类型参数和描述。

### 本次不包含
- 不重建现有 FastAPI、Agent、RAG、SSE、Checkpointer、Milvus 或前端基础设施。
- 不实现本文件未列出的相邻业务功能。

## 3. 现有能力复用与代码检查

复用现有 async tools、ToolNode 和模型工具绑定。

必须先检查当前仓库真实代码、模型、路由、迁移和测试；不得凭计划臆造文件路径或重复造轮子。

## 4. 数据与接口

工具定义、参数 schema、权限上下文和工具测试。

## 5. 业务规则与边界条件

Tool 只读；限制参数、时间范围、调用次数和返回 token；模型不得指定用户身份。

## 6. 安全、权限与隐私

Tool 内部再次校验 ownership；不暴露 SQL、shell、任意 URL、任意 Python。

## 7. 人工审核 / 人工介入

本文件仅注册只读 Tools；不得添加调价/促销执行 Tool。

## 8. 异常与恢复

模型传入非法 ID、超大时间范围、重复调用、工具超时。

## 9. 测试要求

参数校验、跨租户、工具选择和失败返回测试。

## 10. 验收标准

Agent 只能通过白名单工具读取业务数据，工具调用可观测。

## 11. 执行约束

1. 先只读检查并汇报现状、差异、拟修改文件和风险。
2. 等待确认后，仅实施本计划范围。
3. 先补测试，再实现或同步实现；不得删除已有测试来通过检查。
4. 不得修改自动生成的 OpenAPI SDK 文件；如 API schema 变化，按项目既定流程重新生成。
5. 汇报实际修改文件、迁移、测试命令和真实测试结果。

## 12. 验收记录

- 实际修改：新增 `backend/app/domains/analysis/agent_tools.py`（8 个只读工具、`ToolCallGuard`、白名单常量）；在 `backend/app/domains/analysis/query_service.py` 新增 `sales_compare`、`competitor_products` 两个只读委托函数；新增 `backend/tests/ecommerce/test_agent_tools.py`。
- 测试结果：`pytest tests/ecommerce/test_agent_tools.py -q` 23 项通过；与 `test_query_service.py`、`test_dependency_direction.py` 同跑 38 项通过；ruff lint/format 通过。
- 未解决问题：工具尚未接入 LangGraph 图（EC-035）；`query_products` 无关键词搜索；调用时长为软预算。
- 验收结论：已完成（2026-12-07 用户确认验收）。详见 [EC-032-完成总结](../../../plan/completed/04-第4周-经营分析Agent/EC-032-完成总结.md)。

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

