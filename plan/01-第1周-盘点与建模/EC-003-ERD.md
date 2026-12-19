# EC-003 — 电商领域 ERD

> **文档说明：** 依据 `backend/app/models_ecommerce.py` 和 Alembic Migration `e87e0cb945d5`（2026-12-02 重建）。
> 实体关系与外键以实际代码为准；不含未在代码中定义的关联。
> 注：所有业务表均含 `owner_id FK→user.id ON DELETE CASCADE`（多租户隔离），下图省略此公共外键以保持可读性，第 2 节文字表中完整列出。

---

## 1. ER 图（Mermaid erDiagram）

```mermaid
erDiagram
    products {
        uuid id PK
        uuid owner_id
        string sku
        string platform
        string status
        numeric list_price
        string currency
    }
    product_costs {
        uuid id PK
        uuid owner_id
        uuid product_id FK
        numeric unit_cost
        timestamptz effective_from
        timestamptz effective_to
    }
    orders {
        uuid id PK
        uuid owner_id
        string order_no
        string platform
        string status
        timestamptz ordered_at
        numeric total_amount
    }
    order_items {
        uuid id PK
        uuid owner_id
        uuid order_id FK
        uuid product_id FK
        int quantity
        numeric unit_price
        numeric line_amount
    }
    product_daily_metrics {
        uuid id PK
        uuid owner_id
        uuid product_id FK
        date metric_date
        int visits
        numeric revenue
        numeric conversion_rate
    }
    inventory_snapshots {
        uuid id PK
        uuid owner_id
        uuid product_id FK
        int quantity_on_hand
        timestamptz observed_at
    }
    promotions {
        uuid id PK
        uuid owner_id
        string status
        string discount_type
        numeric discount_value
        timestamptz starts_at
    }
    promotion_products {
        uuid id PK
        uuid owner_id
        uuid promotion_id FK
        uuid product_id FK
    }
    competitors {
        uuid id PK
        uuid owner_id
        string name
        string platform
    }
    competitor_products {
        uuid id PK
        uuid owner_id
        uuid competitor_id FK
        string external_id
        string display_name
    }
    competitor_product_links {
        uuid id PK
        uuid owner_id
        uuid competitor_product_id FK
        uuid product_id FK
    }
    collection_runs {
        uuid id PK
        uuid owner_id
        string status
        timestamptz started_at
        int item_total
        int item_ok
        int item_failed
    }
    competitor_snapshots {
        uuid id PK
        uuid owner_id
        uuid competitor_product_id FK
        uuid collection_run_id FK
        numeric price
        string status
        timestamptz observed_at
    }
    products ||--o{ product_costs : "has costs"
    products ||--o{ order_items : "in items (RESTRICT)"
    products ||--o{ product_daily_metrics : "has metrics"
    products ||--o{ inventory_snapshots : "has snapshots"
    products ||--o{ promotion_products : "in promotions"
    products ||--o{ competitor_product_links : "linked to competitors"
    orders ||--|{ order_items : "contains"
    promotions ||--o{ promotion_products : "includes"
    competitors ||--o{ competitor_products : "has products"
    competitor_products ||--o{ competitor_product_links : "linked to own products"
    competitor_products ||--o{ competitor_snapshots : "has snapshots"
    collection_runs ||--o{ competitor_snapshots : "produces (SET NULL)"
```

---

## 2. 实体关系文字说明

| 主表 | 从表 | 关联字段 | 关系 | 删除行为 | 证据 |
|---|---|---|---|---|---|
| user | products | products.owner_id | 1:N | CASCADE | 代码确证 |
| user | orders | orders.owner_id | 1:N | CASCADE | 代码确证 |
| user | promotions | promotions.owner_id | 1:N | CASCADE | 代码确证 |
| user | competitors | competitors.owner_id | 1:N | CASCADE | 代码确证 |
| user | collection_runs | collection_runs.owner_id | 1:N | CASCADE | 代码确证 |
| user | product_costs | product_costs.owner_id | 1:N | CASCADE | 代码确证 |
| user | product_daily_metrics | product_daily_metrics.owner_id | 1:N | CASCADE | 代码确证 |
| user | inventory_snapshots | inventory_snapshots.owner_id | 1:N | CASCADE | 代码确证 |
| user | order_items | order_items.owner_id | 1:N | CASCADE | 代码确证 |
| user | competitor_products | competitor_products.owner_id | 1:N | CASCADE | 代码确证 |
| user | competitor_product_links | competitor_product_links.owner_id | 1:N | CASCADE | 代码确证 |
| user | competitor_snapshots | competitor_snapshots.owner_id | 1:N | CASCADE | 代码确证 |
| user | promotion_products | promotion_products.owner_id | 1:N | CASCADE | 代码确证 |
| products | product_costs | product_costs.product_id | 1:N | CASCADE | 代码确证 |
| products | order_items | order_items.product_id | 1:N | **RESTRICT** | 代码确证 |
| products | product_daily_metrics | product_daily_metrics.product_id | 1:N | CASCADE | 代码确证 |
| products | inventory_snapshots | inventory_snapshots.product_id | 1:N | CASCADE | 代码确证 |
| products | promotion_products | promotion_products.product_id | 1:N (M:N via table) | CASCADE | 代码确证 |
| products | competitor_product_links | competitor_product_links.product_id | 1:N (M:N via table) | CASCADE | 代码确证 |
| orders | order_items | order_items.order_id | 1:N (必须≥1条) | CASCADE | 代码确证 |
| promotions | promotion_products | promotion_products.promotion_id | M:N via table | CASCADE | 代码确证 |
| competitors | competitor_products | competitor_products.competitor_id | 1:N | CASCADE | 代码确证 |
| competitor_products | competitor_product_links | competitor_product_links.competitor_product_id | M:N via table | CASCADE | 代码确证 |
| competitor_products | competitor_snapshots | competitor_snapshots.competitor_product_id | 1:N | CASCADE | 代码确证 |
| collection_runs | competitor_snapshots | competitor_snapshots.collection_run_id | 1:N (可空) | **SET NULL** | 代码确证 |

**M:N 关系说明（代码确证）：**
- `promotions × products` 经 `promotion_products` 中间表，UNIQUE(promotion_id, product_id)。
- `competitor_products × products` 经 `competitor_product_links` 中间表，UNIQUE(competitor_product_id, product_id)。

**RESTRICT 说明（代码确证）：**
- `order_items.product_id → products` 使用 RESTRICT：删除商品前必须先处理所有关联订单明细，保护历史订单数据完整性。

**SET NULL 说明（代码确证）：**
- `competitor_snapshots.collection_run_id → collection_runs` 使用 SET NULL：删除采集批次不清除快照数据，仅将快照的批次引用置空，历史价格数据长期保留。

---

## 3. 迁移偏差（§迁移偏差）

> 本节由 `backend/app/models_ecommerce.py:389-390` 注释引用（`见 EC-003-ERD §迁移偏差`），代码确证。

**competitor_products 唯一键**：EC-002 数据字典原设计唯一键为 `(owner_id, platform, external_id)`，
但 `competitor_products` 表本身无 `platform` 列（平台归属由父表 `competitors` 承载）。
实际实现改为 `UNIQUE(owner_id, competitor_id, external_id)`，以 `competitor_id` 代替 `platform`。

等效性：同一竞品主体（competitor）只属于一个平台，`competitor_id` 已隐含平台信息，
因此新唯一键在业务语义上等价于原设计，且避免了冗余存储平台字段。
原始决策文字已丢失；上述为依据现存代码注释的推断性描述。
