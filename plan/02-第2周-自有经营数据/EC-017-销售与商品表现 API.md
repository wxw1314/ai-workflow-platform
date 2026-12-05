# 销售与商品表现 API

- **计划 ID：** EC-017
- **所属阶段：** 第2周
- **优先级：** P1
- **依赖：** EC-015, EC-016
- **状态：** 已完成（2026-12-03 验收，完成总结见 `plan/completed/02-第2周-自有经营数据/EC-017-完成总结.md`）

## 1. 目标与用户价值

向前端提供商品表现、销售趋势和异常候选数据。

## 2. 功能范围

### 本次包含
- 商品销售趋势、Top/Bottom 商品、指标摘要。
- 明确排序、分页和时间范围。

### 本次不包含
- 不重建现有 FastAPI、Agent、RAG、SSE、Checkpointer、Milvus 或前端基础设施。
- 不实现本文件未列出的相邻业务功能。

## 3. 现有能力复用与代码检查

复用销售 Service，不在 Router 重复写统计 SQL。

Codex 必须先检查当前仓库真实代码、模型、路由、迁移和测试；不得凭计划臆造文件路径或重复造轮子。

## 4. 数据与接口

只读聚合 API 和 OpenAPI schema。

## 5. 业务规则与边界条件

Top/Bottom 只基于有效数据；数据不足时返回空/不足提示，不编造排名。

## 6. 安全、权限与隐私

ownership、最大跨度、结果上限和响应字段最小化。

## 7. 人工审核 / 人工介入

本功能不触发外部写操作。

## 8. 异常与恢复

同值排序稳定、空数据、极端日期范围。

## 9. 测试要求

API 集成测试、跨租户测试、统计值回归测试。

## 10. 验收标准

前端能稳定获取经营摘要和趋势数据，结果与 Service 一致。

## 11. Codex 执行约束

1. 先只读检查并汇报现状、差异、拟修改文件和风险。
2. 等待确认后，仅实施本计划范围。
3. 先补测试，再实现或同步实现；不得删除已有测试来通过检查。
4. 不得修改自动生成的 OpenAPI SDK 文件；如 API schema 变化，按项目既定流程重新生成。
5. 汇报实际修改文件、迁移、测试命令和真实测试结果。

## 12. 验收记录

- 实际修改：
  - 新增 `backend/app/domains/sales/performance_schemas.py`（趋势点、排名、摘要 Schema）
  - 新增 `backend/app/domains/sales/performance_service.py`（趋势、Top/Bottom 排名、汇总 Service）
  - 新增 `backend/app/api/routes/sales_performance.py`（三个只读路由）
  - 新增 `backend/tests/ecommerce/test_sales_performance_service.py`（17 个测试）
  - 新增 `backend/tests/ecommerce/test_sales_performance_api.py`（14 个测试）
  - 修改 `backend/app/api/main.py`（注册 sales_performance router）
  - 修改 `plan/architecture/file-index.md`（新增三个文件条目）
- 测试结果：
  - 新增测试：31 passed
  - 全量 `pytest tests/ecommerce/`：264 passed, 0 failed（基线 233，无回归）
  - `ruff check`（新增文件）：All checks passed
- 未解决问题：
  - 排名接口按订单币种返回，多币种混合时未分币种拆分（与 EC-015 口径一致，留给后续 EC）
  - OpenAPI SDK 未重新生成，前端接入时按项目流程生成
  - 所有改动未提交，由用户检查后操作
- 验收结论：用户于 2026-12-03 确认验收通过。详见 `plan/completed/02-第2周-自有经营数据/EC-017-完成总结.md`。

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

