# 销售统计口径（EC-011）

> 状态：**已定（2026-12-02，用户确认）**。代码依据：`backend/app/domains/sales/service.py`；测试依据：`backend/tests/ecommerce/test_sales_metric_rules.py`、`test_orders_service.py`、`test_orders_api.py`。

## 1. 订单状态是否计入销售额

| 状态 | 计入销售额 | 说明 |
|---|---|---|
| `paid` | 是 | 已支付 |
| `shipped` | 是 | 已发货 |
| `completed` | 是 | 已完成 |
| `pending_payment` | 否 | 未支付，不构成销售 |
| `cancelled` | 否 | 已取消 |
| `closed` | 否 | 已关闭 |
| `refunded` | 否 | 整单退款，不计入净销售额 |

常量：`SALES_COUNTED_STATUSES`。`OrderStatus` 新增枚举值时，`test_every_status_has_defined_treatment` 会失败，提醒同步更新本文档与常量。

## 2. 部分退款

- `OrderStatus` 没有“部分退款”状态，不新增枚举、不加迁移。
- 部分退款订单保持原状态（如 `completed`），用 `order_items.refund_quantity > 0` 与 `orders.refund_amount > 0` 表达。
- 明细净额 = `line_amount × (quantity − refund_quantity) / quantity`，ROUND_HALF_UP 到 0.01。函数：`net_line_amount`。
- 约束：`0 ≤ refund_quantity ≤ quantity`（数据库 CHECK 与 Service 双重保证）。

## 3. 金额与币种

- 全部使用 `Decimal`，不使用 float；订单与明细金额 scale 为 2，单价 scale 为 4。
- 不跨币种合并：统计按币种分组。EC-011 不提供换算；跨币种换算规则仍待产品确认（见 EC-002 §7.5）。
- 明细币种必须与订单币种一致，导入时不一致则整单拒绝（数据库无此约束，由 Service 保证）。

## 4. 订单金额与明细汇总的差异

- 导入时不拒绝，生成 warning，内容为订单号、订单总额、明细合计和差额。
- 无明细订单允许保存，不产生差异 warning（缺失不等于 0，不推测）。
- warning 与拒绝原因不含 `customer_ref` 等客户信息。

## 5. 导入规则

- 幂等键：`(owner_id, platform, order_no)`。已存在则跳过，不更新。
- 单个订单校验失败只拒绝该订单，不产生部分写入（订单与明细在同一嵌套事务内）。
- 明细按 `(owner_id, platform, sku)` 引用商品；商品不存在或属于其他租户则拒绝。
- 单次导入上限 1000 单，每单明细上限 200 行。

## 6. 租户隔离

- 所有查询带 `owner_id`；跨租户访问订单返回 404。
- 数据库没有约束保证 `order_items.owner_id` 与订单、商品的 `owner_id` 一致，由 Service 保证。复合外键需要迁移，留待后续评估。

## 7. 不在 EC-011 范围

- 聚合统计与对账：EC-015。
- 演示数据集：EC-016。
- 销售与商品表现 API：EC-017。
- `conversion_rate`、`units_sold` 与订单明细的对账口径：EC-015 确认。

# 商品日指标口径（EC-012）

> 状态：**已定（2026-12-02，用户确认）**。代码依据：`backend/app/domains/sales/metrics_service.py`；测试依据：`backend/tests/ecommerce/test_product_daily_metrics_rules.py`、`test_product_daily_metrics_service.py`、`test_product_daily_metrics_api.py`。

## 8. 日期归属与时区

- `metric_date` 为业务日，按 `settings.SHOP_TIMEZONE`（默认 `Asia/Shanghai`）切日；时间戳仍存 UTC。
- 函数：`business_date(ts, tz_name=None)`，入参必须带时区，naive datetime 抛 `ValueError`。
- 例：UTC 2026-11-01 15:59:59 属于 11-01，UTC 16:00:00 属于上海 11-02。

## 9. 日指标性质与 NULL 规则

- `product_daily_metrics` 是原始事实表，由导入写入；聚合在查询层实时计算，不落派生表，也不由订单重算（对账见 EC-015）。
- NULL 表示数据缺失，不等于 0。缺失的流量数据不得填 0；0 是已知值。
- 汇总只累加已知值，并返回每个指标的 `known_days`；区间内某指标全部缺失时 `total` 为 `null`。
- 区间内没有任何数据的日期不补行；`days_in_range` 为闭区间天数。

## 10. 币种、转化率与退款

- 汇总按币种分组，不跨币种合并。
- 不汇总 `conversion_rate`，只返回已存储值；汇总口径留给 EC-015。
- 汇总包含 visits、orders、units_sold、revenue、refund_amount。
- `refund_amount` 允许负值（退款调整），原值计入合计，并返回 `negative_refund_days`；不取绝对值、不截断。导入时负值生成 warning。

## 11. 查询与导入规则

- 查询：先按 `owner_id` 校验商品归属，跨租户返回 404；日期跨度上限 366 天（闭区间），起止颠倒返回 422；分页上限 100。
- 导入幂等键：`(owner_id, product_id, metric_date)`，已存在则跳过，不覆盖；商品按 `(owner_id, platform, sku)` 查找。
- 单行失败只拒绝该行；`conversion_rate` 非空要求 `visits > 0`；单次上限 1000 行。
- 数据库不保证 `product_daily_metrics.owner_id` 与 `products.owner_id` 一致，由 Service 保证。

# 库存快照口径（EC-013）

> 状态：**已定（2026-12-02，用户确认）**。代码依据：`backend/app/domains/sales/inventory_service.py`；测试依据：`backend/tests/ecommerce/test_inventory_rules.py`、`test_inventory_service.py`、`test_inventory_api.py`。

## 12. 库存的性质与未知/零库存语义

- `inventory_snapshots` 是时间点事实，只追加不覆盖，无 `updated_at`。
- `quantity_on_hand` 为 NULL 表示库存未知，0 是已知的零库存，二者不得混淆；数量必须为整数且 ≥ 0，不允许负库存（数据库 CHECK 与 Schema 双重保证）。
- 缺失的时间点不补行。

## 13. 当前库存

- 当前库存 = `observed_at <= as_of`（默认当前时间）的最新一条快照；乱序到达按 `observed_at` 排序，晚到的旧快照不改变当前库存。
- 状态：`known`（含 0）、`unknown`（最新快照数量为 NULL）、`no_data`（无快照）。
- 最新快照为 NULL 时返回 `unknown`，不回退成 0，同时附 `last_known_quantity` 与 `last_known_observed_at` 供参考，不替代当前库存。

## 14. 采集延迟

- 延迟 = `collected_at - observed_at`；超过 `DELAY_THRESHOLD`（24 小时）标记 `delayed`，恰好等于阈值仍为 `on_time`；采集早于观测不算延迟。
- `collected_at` 缺失时标记 `unknown`，延迟秒数为 `null`，不当作 0。
- 函数：`classify_delay`，入参必须带时区。

## 15. 查询与导入规则

- 查询：先按 `owner_id` 校验商品归属，跨租户返回 404；历史查询为半开区间 `[start, end)`，必须带时区，`end` 晚于 `start`，跨度上限 366 天，否则返回 422；分页上限 100。
- 导入幂等键：`(owner_id, product_id, observed_at)`，已存在则跳过，不覆盖；若数量或仓库与已存记录不同，在报告 `conflicts` 中标记，不更新。商品按 `(owner_id, platform, sku)` 查找。
- `warehouse` 不在唯一键内，仅作记录字段；多仓汇总与唯一键调整留待后续评估。
- `observed_at` 缺时区或晚于当前时间超过 `FUTURE_TOLERANCE`（5 分钟）则拒绝该行；单行失败只拒绝该行；单次上限 1000 行。
- 数据库不保证 `inventory_snapshots.owner_id` 与 `products.owner_id` 一致，由 Service 保证。

# 促销活动口径（EC-014）

## 16. 促销的性质与折扣值

- `promotions` 与 `promotion_products` 由 EC-003 提供，EC-014 只做只读查询，不提供创建、修改或发布能力；真实发布促销必须走第 5 周审批闭环。
- `discount_value` 原样输出，不换算。`percent_off` 按“折”理解（用户 2026-12-03 确认）：85 表示 85 折，即付原价的 85%，不是减 85%；取值范围 (0, 100]，100 表示不打折。
- `promotions` 没有币种列，统一按人民币 CNY 处理（用户 2026-12-03 确认），响应带 `currency: CNY`；该币种是约定而非数据库事实，若商品币种不是 CNY，需后续迁移为促销补币种列。
- 本模块不计算最终成交价，也不评估多活动叠加规则，响应带 `note` 说明。
- 折扣异常只标记不隐藏：`percent_off` 不在 (0, 100]，或 `amount_off` / `fixed_price` 为 0，写入 `data_warnings`。数据库只保证 `discount_value >= 0`。

## 17. 时间区间与状态

- 促销生效区间为 `[starts_at, ends_at)`，`ends_at` 为 NULL 表示无结束时间。首尾恰好相接不算重叠。
- 查询窗口 `[start, end)` 与促销重叠的条件：`starts_at < end AND (ends_at IS NULL OR ends_at > start)`。窗口必须带时区，`end` 晚于 `start`，跨度上限 366 天，否则返回 422。
- 时间统一按 UTC 输出，不使用 `SHOP_TIMEZONE`：促销是时间点区间，不涉及业务日。
- 返回存储的 `status`，同时返回按 `as_of` 派生的 `time_state`（`upcoming` / `running` / `expired`，`starts_at` 当刻即 running，`ends_at` 当刻即 expired）。两者不一致（如 `active` 但已过期）写入 `data_warnings`，不改写数据库。

## 18. 叠加标记与缺失关联

- 同一商品在查询窗口内时间重叠的促销，各自带 `overlaps_with`（其他促销 ID），顶层 `has_overlap` 为 true。只标记，不推算成交价。
- 没有关联商品的促销在列表中标记 `product_count = 0` 与 `no associated products`，不会出现在商品维度查询中。已归档商品仍可查询历史促销。
- 商品促销背景默认只返回 `scheduled / active / ended`，`draft` / `cancelled` 需显式传 `status`。命中超过 100 条时只返回前 100 条并标记 `truncated`。

## 19. 权限与已知缺口

- `owner_id` 只取认证用户；商品和促销先校验归属，跨租户返回 404。商品维度查询同时用 `promotions.owner_id` 和 `promotion_products.owner_id` 过滤。
- 数据库保证 `promotion_products.owner_id` 与 `promotions.owner_id`、`products.owner_id` 一致（2026-12-03 迁移 `a7c3d9e1f2b4`）：`products`、`promotions` 各有 `UNIQUE(id, owner_id)`，关联表用复合外键 `(promotion_id, owner_id)`、`(product_id, owner_id)` 引用它们，均为 `ON DELETE CASCADE`。owner 不一致的关联行在插入时即被数据库拒绝；Service 的 owner 双重过滤保留为纵深防御。
- `promotion_products` 已有以 `product_id` 开头的索引 `ix_promotion_products_product_id`，按商品查询可走该索引。

# 销售指标聚合与对比（EC-015）

> 状态：**已定（2026-12-03，用户确认）**。代码依据：`backend/app/domains/sales/stats_service.py`；测试依据：`backend/tests/ecommerce/test_sales_stats_rules.py`、`test_sales_stats_service.py`、`test_sales_stats_api.py`。

## 20. 聚合数据源与计算规则

- **数据源：** `orders` + `order_items`，仅计入 `SALES_COUNTED_STATUSES`（`paid` / `shipped` / `completed`）。
- **销售额：** 各明细 `net_line_amount` 之和，复用 EC-011 的 `net_line_amount` 函数（ROUND_HALF_UP 到分）。
- **销量：** 各明细净数量 `(quantity - refund_quantity)` 之和。
- **订单数：** 计入口径的不重复订单数（`COUNT(DISTINCT order_id)`）。
- **日期归属：** 入参为业务日闭区间 `[date_from, date_to]`，按 `SHOP_TIMEZONE` 转为 UTC 半开区间 `[date_from 00:00, date_to+1 00:00)` 匹配 `orders.ordered_at`，与 EC-012 日切逻辑一致。
- **币种：** 聚合结果取第一个明细的 `currency`；无订单时默认 `CNY`。同一商品不跨币种聚合（由 EC-011 导入保证单一商品单一币种）。

## 21. 变化率与零除处理

- **变化率公式：** `(current - base) / base`，精度 4 位小数。
- **零除处理：** `base = 0` 时返回 `{"status": "not_computable", "value": null}`，不填充 0 或无穷。
- **缺失处理：** base 期无订单（销售额/销量/订单数为 0）时，变化率同样返回 `not_computable`。
- **负值：** 允许负值参与计算（退款场景可能出现），如 base = -10，current = -5，变化率 = -0.5。

## 22. 双期对比与区间重叠

- **重叠判断：** 两个闭区间 `[base_from, base_to]` 与 `[current_from, current_to]` 重叠条件：`base_from <= current_to AND current_from <= base_to`；首尾恰好相接不算重叠。
- **默认拒绝：** 区间重叠时 `compare_sales` 抛 `DateRangeError`（返回 422），除非调用方显式传 `allow_overlap=True`。
- **重叠警告：** `allow_overlap=True` 时仍计算，但在 `comparison_note` 中附加 `"Warning: base and current periods overlap; comparison may be misleading."`。

## 23. 覆盖率与缺失提示

- **days_in_range：** 闭区间天数 `(date_to - date_from).days + 1`。
- **days_with_orders：** 区间内有计入销售订单的不重复业务日数（按 `SHOP_TIMEZONE` 切日）。
- **missing_note：** `days_with_orders < days_in_range` 时生成，格式：`"{missing_days} day(s) in range have no sales orders for this product."`；全覆盖时为 `null`。
- **不补零：** 缺失的日期不补行；无订单时三项指标均为 0，但 `days_with_orders = 0`。

## 24. 权限与查询边界

- **租户隔离：** 先按 `owner_id` 校验商品归属（调用 `get_product`），跨租户抛 `ProductNotFoundError`（返回 404）。
- **日期范围：** 单期最长 366 天（闭区间），起止颠倒或超限抛 `DateRangeError`（返回 422）。
- **性能保护：** 聚合查询带 `owner_id` + `product_id` + `status IN (...)` + `ordered_at` 范围过滤，走 `ix_orders_owner_ordered_at` 和 `ix_orders_owner_status` 索引。
- **口径说明：** 响应自带 `metric_definition` 字段，说明聚合源、净额与净数量计算规则。

## 25. 不在 EC-015 范围

- **商品维度批量聚合：** 单次只聚合一个商品；多商品聚合留给 EC-017。
- **转化率汇总：** 只聚合订单维度指标；`conversion_rate` 汇总口径留给后续 EC。
- **日指标对账：** `product_daily_metrics` 与订单明细的对账留给后续 EC。
