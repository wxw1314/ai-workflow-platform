# 经营分析确定性计算 Services

- **计划 ID：** EC-033
- **所属阶段：** 第4周
- **优先级：** P0
- **依赖：** EC-015, EC-027, EC-030
- **状态：** 已完成（2026-12-07 验收）

## 1. 目标与用户价值

将销量变化、转化变化、价差和异常检测交给代码计算。

## 2. 功能范围

### 本次包含

- calculate_sales_change。
- calculate_conversion_change（数据支持时）。
- calculate_price_gap。
- detect_sales_anomalies。
- build_evidence_bundle。

### 本次不包含

- 不重建现有 FastAPI、Agent、RAG、SSE、Checkpointer、Milvus 或前端基础设施。
- 不实现本文件未列出的相邻业务功能。

## 3. 现有能力复用与代码检查

复用现有数据查询结果，不在 LLM 中做关键算术。

必须先检查当前仓库真实代码、模型、路由、迁移和测试；不得凭计划臆造文件路径或重复造轮子。

## 4. 数据与接口

纯 Python Service 和单元测试。

## 5. 业务规则与边界条件

缺失数据不视为 0；基期为 0 不输出无穷；阈值需配置且有解释；异常只是候选而非因果结论。

## 6. 安全、权限与隐私

限制输入规模；避免把其他租户聚合数据带入计算。

## 7. 人工审核 / 人工介入

本功能不触发外部写操作。

## 8. 异常与恢复

小样本、极端值、数据断档、重复指标、单位不一致。

## 9. 测试要求

边界值、属性/表驱动测试、与人工计算对照。

## 10. 验收标准

关键数字稳定可复算，异常解释包含阈值和数据覆盖情况。

## 11. 执行约束

1. 先只读检查并汇报现状、差异、拟修改文件和风险。
2. 等待确认后，仅实施本计划范围。
3. 先补测试，再实现或同步实现；不得删除已有测试来通过检查。
4. 不得修改自动生成的 OpenAPI SDK 文件；如 API schema 变化，按项目既定流程重新生成。
5. 汇报实际修改文件、迁移、测试命令和真实测试结果。

## 12. 验收记录

- 实际修改：新增 `backend/app/domains/analysis/computation_schemas.py`（计算契约与中文注释）、`backend/app/domains/analysis/computation_service.py`（calculate_sales_change、calculate_conversion_change、calculate_price_gap、detect_sales_anomalies、build_evidence_bundle）、`backend/tests/ecommerce/test_computation_service.py`（34 项测试）；新增交接 `plan/handoffs/EC-033.md`。无数据库迁移、无路由/SDK 变更。
- 测试结果：`../.venv/bin/python -m pytest --noconftest tests/ecommerce/test_computation_service.py -q` 34 项通过；加 `test_evidence_schemas.py`、`test_dependency_direction.py` 共 71 项通过；`ruff check`、`ruff format --check`、`git diff --check` 通过。
- 未解决问题：店铺级双期聚合需调用方组合既有 `sales_summary`；转化率依赖数据集提供 `visits`；异常检测为统计候选，需结合覆盖率与断档解释。
- 验收结论：已验收通过（2026-12-07），完成总结见 [EC-033-完成总结](../../completed/04-第4周-经营分析Agent/EC-033-完成总结.md)。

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
