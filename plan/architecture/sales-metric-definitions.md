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
