# 竞品 CSV 导入与校验

- **计划 ID：** EC-023
- **所属阶段：** 第3周
- **优先级：** P0
- **依赖：** EC-021, EC-022
- **状态：** 已完成（2026-12-04）

## 1. 目标与用户价值

允许用户通过 CSV 导入竞品价格记录，作为第一版可靠数据入口。

## 2. 功能范围

### 本次包含
- CSV 模板、字段映射、预览/校验、导入结果。
- 支持错误行反馈和批次记录。

### 本次不包含
- 不重建现有 FastAPI、Agent、RAG、SSE、Checkpointer、Milvus 或前端基础设施。
- 不实现本文件未列出的相邻业务功能。

## 3. 现有能力复用与代码检查

复用现有文件上传/解析基础设施（若适用），不要复制一套通用上传系统。

Codex 必须先检查当前仓库真实代码、模型、路由、迁移和测试；不得凭计划臆造文件路径或重复造轮子。

## 4. 数据与接口

导入 Service、模板和批次结果。

## 5. 业务规则与边界条件

限制文件大小/行数/列数；日期格式和币种明确；重复行按幂等规则处理；部分成功策略明确。

## 6. 安全、权限与隐私

校验文件签名/MIME；防路径穿越；CSV 公式注入；禁止任意文件路径；错误报告不得泄露其他租户数据。

## 7. 人工审核 / 人工介入

导入仅写入本系统数据，不触发外部平台写操作；异常批次可由用户确认重试。

## 8. 异常与恢复

编码异常、列缺失、非法金额、重复记录、超大文件和部分失败。

## 9. 测试要求

恶意 CSV、公式单元格、跨租户导入、重复导入和错误行测试。

## 10. 验收标准

用户能预览、导入并获得逐行结果；非法数据不污染正式快照。

## 11. Codex 执行约束

1. 先只读检查并汇报现状、差异、拟修改文件和风险。
2. 等待确认后，仅实施本计划范围。
3. 先补测试，再实现或同步实现；不得删除已有测试来通过检查。
4. 不得修改自动生成的 OpenAPI SDK 文件；如 API schema 变化，按项目既定流程重新生成。
5. 汇报实际修改文件、迁移、测试命令和真实测试结果。

## 12. 验收记录

- 实际修改：新增 `backend/app/domains/competitors/import_schemas.py`、`import_service.py`、`backend/app/api/routes/competitor_imports.py`、迁移 `f3b8c1d5a7e2`（新建 `competitor_import_batches`）、`backend/tests/ecommerce/test_competitor_import_service.py`（21 个用例）、`test_competitor_import_api.py`（12 个用例）、`plan/handoffs/EC-023.md`；修改 `backend/app/models_ecommerce.py`（新增 `CompetitorImportBatch`）、`backend/app/api/main.py`（注册路由）、`plan/architecture/file-index.md`。未改 `snapshot_service.py`、`snapshot_schemas.py` 与 OpenAPI SDK 生成物。
- 测试结果：`ruff check`（全部新增与修改文件）通过；新增 33 个用例 33 passed；完整 `python -m pytest tests/ecommerce/ -q` 374 passed，退出码 0（原 341 + 新增 33）；迁移 `upgrade → downgrade -1 → upgrade` 往返通过，当前 head `f3b8c1d5a7e2`。未运行 `tests/api/`、`tests/crud/`、`tests/test_rate_limit.py`。
- 未解决问题：快照与批次未建立外键关联（`collection_run_id` 仍为 NULL）；每行单独 commit，导入非整体事务；导入端点未加业务限流；测试与开发共用同一个数据库；OpenAPI SDK 重新生成仍待处理；批次表不保留逐行错误明细。后端代码已由用户在 commit `9a18b2f` 提交（提交信息写作"导出"，实际为导入），文档改动未 commit。
- 验收结论：用户于 2026-12-04 验收通过。完成总结见 `plan/completed/03-第3周-竞品数据/EC-023-完成总结.md`。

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

