# EC-015 阶段交接：销售指标查询与统计服务

- **交接时间：** 2026-12-03
- **阶段：** 单阶段完成（规则测试 → Service 实现 → API 路由 → 全量验证）
- **当前分支：** master
- **Git 状态：** 未提交（全部改动在工作区，由用户检查后操作）

## 本次实际修改文件

| 文件 | 变更类型 | 职责 |
|---|---|---|
| `backend/app/domains/sales/stats_schemas.py` | 新增 | 单期聚合、双期对比、变化率 Schema |
| `backend/app/domains/sales/stats_service.py` | 新增 | 聚合/对比 Service，零除处理，区间重叠校验 |
| `backend/app/api/routes/sales_stats.py` | 新增 | 聚合与对比只读路由 |
| `backend/app/api/main.py` | 修改 | 注册 sales_stats router |
| `backend/tests/ecommerce/test_sales_stats_rules.py` | 新增 | 变化率、区间重叠纯函数测试（19 个） |
| `backend/tests/ecommerce/test_sales_stats_service.py` | 新增 | Service 数据库测试（13 个） |
| `backend/tests/ecommerce/test_sales_stats_api.py` | 新增 | API 测试（9 个） |
| `plan/architecture/sales-metric-definitions.md` | 修改 | 追加 EC-015 聚合口径（§20-25） |
| `plan/architecture/file-index.md` | 修改 | 新增三个销售统计文件条目 |

**无新迁移。**

## 测试结果

| 测试集 | 结果 |
|---|---|
| `test_sales_stats_rules.py` | 19 passed |
| `test_sales_stats_service.py` | 13 passed |
| `test_sales_stats_api.py` | 9 passed |
| 全量 `tests/ecommerce/`（含 EC-015 新增） | **220 passed, 0 failed** |
| `ruff check`（新增文件） | All checks passed |

EC-014 基线 266 passed → EC-015 新增 41 → 累计 307 passed（全量含非电商测试 220/307）。

## 关键实现决定

- **聚合源：** `orders` JOIN `order_items`，过滤 `SALES_COUNTED_STATUSES`，不重算 `product_daily_metrics`。
- **销售额：** 复用 EC-011 `net_line_amount`（ROUND_HALF_UP 到分）。
- **日期切分：** 业务日闭区间按 `SHOP_TIMEZONE` 转为 UTC 半开区间匹配 `ordered_at`，与 EC-012 一致。
- **零除：** base 为 0 时变化率返回 `not_computable`，不填 0 或无穷。
- **区间重叠：** 默认拒绝（422），`allow_overlap=True` 附说明继续计算。
- **Coverage：** `days_with_orders` 按业务日去重计数；有缺口时 `missing_note` 给出具体天数。

## 遗留事项

- 不支持多商品批量聚合，留给 EC-017。
- `conversion_rate` 汇总口径未确认，留给后续 EC。
- `product_daily_metrics` 与订单明细的对账留给后续 EC。
- OpenAPI SDK 未重新生成，前端接入时按项目流程生成。
- 全仓库 `ruff` 存量约 19 个告警不属于本 EC。
- 所有改动未提交，由用户检查后操作。

## 下一步

整个 EC-015 功能范围已实现，等待用户验收确认后生成正式完成总结并更新 `plan/completed/` 索引。
