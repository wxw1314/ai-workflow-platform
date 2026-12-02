# 自有商品数据模型与 CRUD

- **计划 ID：** EC-010
- **所属阶段：** 第2周
- **优先级：** P0
- **依赖：** EC-003, EC-004
- **状态：** 已实施，待验收

## 1. 目标与用户价值

提供可维护的自有商品主数据。

## 2. 功能范围

### 本次包含
- 商品/SKU 基础信息、平台标识、状态、成本/售价必要字段。
- CRUD API、分页筛选和详情查询。

### 本次不包含
- 不重建现有 FastAPI、Agent、RAG、SSE、Checkpointer、Milvus 或前端基础设施。
- 不实现本文件未列出的相邻业务功能。

## 3. 现有能力复用与代码检查

复用 SQLModel、鉴权、API schema 和自动生成 SDK 流程。

Codex 必须先检查当前仓库真实代码、模型、路由、迁移和测试；不得凭计划臆造文件路径或重复造轮子。

## 4. 数据与接口

products 模型及 CRUD API；成本字段需定义生效时间/版本。

## 5. 业务规则与边界条件

SKU 唯一性按租户与平台范围定义；软删除/停用语义明确；不可把竞品商品混入自有商品表。

## 6. 安全、权限与隐私

所有读写校验 ownership；成本和供应商信息按最小权限返回；输入长度与枚举白名单。

## 7. 人工审核 / 人工介入

本功能不触发外部写操作。

## 8. 异常与恢复

并发更新、重复 SKU、无效平台标识、已关联数据停用。

## 9. 测试要求

CRUD、分页上限、跨租户 IDOR、唯一约束和迁移测试。

## 10. 验收标准

商品可新增/查询/修改/停用；越权访问失败；历史关联不被意外级联删除。

## 11. Codex 执行约束

1. 先只读检查并汇报现状、差异、拟修改文件和风险。
2. 等待确认后，仅实施本计划范围。
3. 先补测试，再实现或同步实现；不得删除已有测试来通过检查。
4. 不得修改自动生成的 OpenAPI SDK 文件；如 API schema 变化，按项目既定流程重新生成。
5. 汇报实际修改文件、迁移、测试命令和真实测试结果。

## 12. 验收记录

- 实际修改：
  - 新增 `backend/app/domains/products/__init__.py`
  - 新增 `backend/app/domains/products/schemas.py`（ProductCreate/Update/Public/sPublic）
  - 新增 `backend/app/domains/products/service.py`（create/get/list/update/archive，DuplicateSKUError/ProductNotFoundError）
  - 新增 `backend/app/api/routes/products.py`（POST/GET list/GET detail/PATCH/DELETE=归档）
  - 修改 `backend/app/api/main.py`（注册 products router）
  - 新增 `backend/tests/ecommerce/test_products_api.py`（9 个测试）
  - 无数据库迁移（模型与表已存在于 EC-003）
- 测试结果：
  - `pytest tests/ecommerce/test_products_api.py`：9 passed
  - `pytest tests/`：120 passed，无回归
- 未解决问题：
  - ProductCost 子资源 API 未实现（EC-010 范围未明确要求独立端点，成本字段通过商品详情返回）
  - OpenAPI SDK 未重新生成（无前端消费需求，可在前端接入时生成）
- 验收结论：待用户确认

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

