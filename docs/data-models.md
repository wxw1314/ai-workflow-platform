# 数据模型说明

本项目共 30 张数据表，分布在六个电商领域 + 通用基础层。

## ERD（领域关系总览）

```
users
  │  owner_id（全部电商表）
  │
  ├── products ──────────────── product_costs
  │       │
  │       ├── order_items ◄──── orders
  │       ├── product_daily_metrics
  │       ├── inventory_snapshots
  │       ├── promotion_products ◄── promotions
  │       ├── competitor_product_links ◄── competitor_products ◄── competitors
  │       └── pricing_fee_configs
  │
  ├── approval_requests ──── approval_actions ──── action_executions
  │
  ├── monitoring_tasks ──── monitoring_task_runs
  │       └── alerts ──── alert_notifications
  │
  ├── competitor_snapshots ──── collection_runs
  │
  ├── knowledge_bases ──── documents ──── document_chunks（Milvus 同步）
  │       └── conversations ──── analysis_conversations
  │
  └── audit_logs
```

---

## 领域一：商品（products）

### `products`

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | UUID | 主键 |
| `owner_id` | UUID | FK → users，租户隔离 |
| `name` | VARCHAR | 商品名称 |
| `sku` | VARCHAR | SKU（owner 内唯一） |
| `category` | VARCHAR | 品类 |
| `list_price` | NUMERIC(12,4) | 标价，用于价差计算 |
| `currency` | VARCHAR(3) | 币种（ISO 4217） |
| `is_archived` | BOOLEAN | 软删标记 |
| `is_demo` | BOOLEAN | 演示数据标记 |
| `created_at` | TIMESTAMP WITH TIME ZONE | |

### `product_costs`

成本版本历史，区间不重叠（CHECK 约束）。

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | UUID | 主键 |
| `product_id` | UUID | FK → products |
| `owner_id` | UUID | FK → users（复合外键） |
| `cost` | NUMERIC(12,4) | 成本金额 |
| `currency` | VARCHAR(3) | |
| `effective_from` | DATE | 生效开始日 |
| `effective_to` | DATE | 生效结束日（NULL = 当前生效） |

---

## 领域二：销售（sales）

### `orders`

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | UUID | 主键 |
| `owner_id` | UUID | FK → users |
| `external_order_id` | VARCHAR | 外部单号（owner 内唯一） |
| `status` | ENUM | `pending` / `confirmed` / `shipped` / `delivered` / `cancelled` / `refunded` / `partial_refund` |
| `ordered_at` | TIMESTAMP WITH TIME ZONE | |
| `currency` | VARCHAR(3) | |
| `is_demo` | BOOLEAN | |

### `order_items`

| 字段 | 类型 | 说明 |
|---|---|---|
| `product_id` | UUID | FK → products RESTRICT |
| `quantity` | INTEGER | |
| `unit_price` | NUMERIC(12,4) | 实际售价快照 |
| `discount_amount` | NUMERIC(12,4) | 折扣金额 |
| `refunded_quantity` | INTEGER | 退款数量 |

### `product_daily_metrics`

原始事实表（导入写入，不落派生值），按商品+业务日+来源幂等唯一。

| 字段 | 类型 | 说明 |
|---|---|---|
| `business_date` | DATE | 业务日（SHOP_TIMEZONE 换算） |
| `page_views` | INTEGER | 访问量 |
| `visitors` | INTEGER | 访客数 |
| `conversion_rate` | NUMERIC(8,4) | 转化率 |
| `source_type` | ENUM | `import` / `api` / `demo` |

### `inventory_snapshots`

每次采集写入，冲突只标记不覆盖。

| 字段 | 类型 | 说明 |
|---|---|---|
| `available_quantity` | INTEGER | 可用库存 |
| `reserved_quantity` | INTEGER | 预占库存 |
| `snapshotted_at` | TIMESTAMP WITH TIME ZONE | 采集时刻 |
| `has_conflict` | BOOLEAN | 同一时刻多来源不一致标记 |

### `promotions` / `promotion_products`

| 关键字段 | 说明 |
|---|---|
| `start_at` / `end_at` | 活动区间（CHECK 不重叠） |
| `discount_type` | `percentage` / `fixed` / `bundle` |
| `status` | 派生状态（`upcoming` / `active` / `ended`） |
| `has_overlap` | 与其他活动区间重叠标记 |
| `has_abnormal_discount` | 折扣异常标记（>100% 或负数） |

---

## 领域三：竞品（competitors）

### `competitors`

| 字段 | 类型 | 说明 |
|---|---|---|
| `platform` | VARCHAR | 平台名称 |
| `external_id` | VARCHAR | 平台内唯一标识（owner 内唯一） |
| `is_archived` | BOOLEAN | 软删 |

### `competitor_products` / `competitor_product_links`

- `competitor_products`：竞品商品实体（`product_url` 仅存不抓取，校验 http/https、拒绝内嵌凭据）。
- `competitor_product_links`：自有商品与竞品商品多对多关联（`status`: `active` / `inactive`）。

### `competitor_snapshots`

只追加写入，幂等键 `(competitor_product_id, source_ref, observed_at)`。

| 字段 | 类型 | 说明 |
|---|---|---|
| `price` | NUMERIC(12,4) | 竞品价格（非 ok 状态为 NULL） |
| `status` | ENUM | `ok` / `missing` / `unavailable` / `error` |
| `source_type` | ENUM | `manual` / `csv` / `provider` |
| `has_conflict` | BOOLEAN | 同一时刻来源冲突标记 |
| `collection_run_id` | UUID | FK → collection_runs（SET NULL） |

### `collection_runs`

采集批次元数据（逻辑归属 monitoring，物理定义在 `models_ecommerce.py`）。

| 字段 | 类型 | 说明 |
|---|---|---|
| `status` | ENUM | `running` / `succeeded` / `partial` / `failed` |
| `item_total` / `item_ok` / `item_failed` | INTEGER | 批次统计 |
| `error_summary` | TEXT | 截断至 1000 字符 |

---

## 领域四：定价（pricing）

### `pricing_fee_configs`

费用配置版本，计算定价时使用生效版本。

| 字段 | 类型 | 说明 |
|---|---|---|
| `fee_type` | VARCHAR | 费用类型（平台佣金、物流等） |
| `rate` | NUMERIC(8,4) | 费率（百分比） |
| `effective_from` | DATE | |

---

## 领域五：审批（approvals）

### `approval_requests`

| 字段 | 类型 | 说明 |
|---|---|---|
| `action_type` | ENUM | `price_adjust` / `promotion_publish` |
| `target_type` | ENUM | `product` / `promotion` |
| `target_id` | UUID | 操作对象 |
| `payload` | JSONB | `before` / `after` 规范化结构（深度≤4，≤16KiB） |
| `payload_hash` | VARCHAR | SHA-256，执行前重新校验 |
| `status` | ENUM | `pending` / `approved` / `rejected` / `executed` / `expired` / `failed` |
| `version` | INTEGER | 乐观锁 |

### `approval_actions`

只追加审计，`seq` 单调递增。

### `action_executions`

| 字段 | 说明 |
|---|---|
| `idempotency_key` | `(owner_id, idempotency_key)` 唯一，防重复执行 |
| `result` | `succeeded` / `failed` / `unknown` |
| `executed_at` | 执行时刻 |

---

## 领域六：监控（monitoring）

### `monitoring_tasks`

告警规则配置（阈值与触发条件）。

### `monitoring_task_runs`

每次规则评估结果。

### `alerts` / `alert_notifications`

| 字段 | 说明 |
|---|---|
| `severity` | `info` / `warning` / `critical` |
| `status` | `open` / `acknowledged` / `resolved` |

---

## 通用层

### `audit_logs`

所有外部写操作的不可删除记录：操作类型、对象、前后状态、执行人、时间。

### `analysis_conversations`

Agent 对话会话，含 LangGraph `thread_id`，关联 `knowledge_base_id`（可为 NULL）。

---

## 设计规则

1. **所有业务表含 `owner_id`**（FK → users，CASCADE），服务层强制 `WHERE owner_id = ?` 过滤。
2. **金额用 NUMERIC(12,4)**，不用 float，Decimal 运算 ROUND_HALF_UP。
3. **只追加**：审批动作、执行记录、快照、审计日志不物理删除。
4. **软删**：商品（`is_archived`）、竞品（`is_archived`），历史数据可查。
5. **幂等写入**：竞品快照、订单导入、日指标导入均有唯一约束，冲突时标记而非覆盖。
6. **演示数据隔离**：`is_demo=True` / `source_type=demo`，可安全清除而不影响真实数据。
