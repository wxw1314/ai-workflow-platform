# 电商只读业务查询 Services

- **计划 ID：** EC-031
- **所属阶段：** 第4周
- **优先级：** P0
- **依赖：** EC-010, EC-015, EC-021, EC-027
- **状态：** 已完成（2026-12-07 验收）

## 1. 目标与用户价值

提供 Agent 和 API 共用的只读业务查询能力。

## 2. 功能范围

### 本次包含
- 商品、销售、流量（数据集支持时）、库存、促销、竞品和快照查询。
- 统一时间范围和分页参数。

### 本次不包含
- 不重建现有 FastAPI、Agent、RAG、SSE、Checkpointer、Milvus 或前端基础设施。
- 不实现本文件未列出的相邻业务功能。

## 3. 现有能力复用与代码检查

复用现有 SQLModel Service/Repository 风格。

必须先检查当前仓库真实代码、模型、路由、迁移和测试；不得凭计划臆造文件路径或重复造轮子。

## 4. 数据与接口

只读 Service 接口和测试。

## 5. 业务规则与边界条件

禁止任意 SQL；默认最大时间跨度和结果数量；无数据返回明确空结果。

## 6. 安全、权限与隐私

Service 内强制 ownership；Tool 调用身份从可信上下文注入，不接受模型伪造 tenant_id。

## 7. 人工审核 / 人工介入

本功能只读，不触发审批。

## 8. 异常与恢复

数据库超时、无权限、数据缺失、结果过大。

## 9. 测试要求

Service 单测、权限测试、查询性能与边界测试。

## 10. 验收标准

所有查询可由 API/Agent 安全复用，返回稳定结构。

## 11. 执行约束

1. 先只读检查并汇报现状、差异、拟修改文件和风险。
2. 等待确认后，仅实施本计划范围。
3. 先补测试，再实现或同步实现；不得删除已有测试来通过检查。
4. 不得修改自动生成的 OpenAPI SDK 文件；如 API schema 变化，按项目既定流程重新生成。
5. 汇报实际修改文件、迁移、测试命令和真实测试结果。

## 12. 验收记录

- 实际修改：新增 `backend/app/domains/analysis/query_schemas.py`、`backend/app/domains/analysis/query_service.py`、`backend/tests/ecommerce/test_query_service.py`；更新 `plan/architecture/file-index.md`；新增 `plan/handoffs/EC-031.md`。未改动既有 Service、路由、模型、迁移和 OpenAPI SDK。
- 测试结果：`pytest tests/ecommerce/test_query_service.py -q` → 35 passed；与 `test_dependency_direction.py` 同跑通过；`ruff check`、`ruff format --check` 通过。
- 未解决问题：门面未接入路由与 Agent Tool（由后续 EC 承接）；排名接口无上游总数，`total` 取当前页条数。
- 验收结论：2026-12-07 用户确认验收，归档为 [EC-031-完成总结](../../completed/04-第4周-经营分析Agent/EC-031-完成总结.md)。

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

