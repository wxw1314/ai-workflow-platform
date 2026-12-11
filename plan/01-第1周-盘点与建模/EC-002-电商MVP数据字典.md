# EC-002 — 电商 MVP 业务范围与数据字典

- **计划 ID：** EC-002
- **所属阶段：** 第1周
- **优先级：** P0
- **依赖：** EC-000
- **状态：** 已完成（代码已实现；本文档依据现存代码和数据库于 2026-12-02 重建）
- **关联文件：** `EC-003-电商领域数据库设计.md`、`EC-003-ERD.md`

> **文档说明：** 原始文档因 `plan/` 目录替换而丢失，Git 历史中从未提交过正文。
> 本文依据 `backend/app/models_ecommerce.py`（Alembic Revision `e87e0cb945d5`，工作区未提交）、
> `backend/tests/ecommerce/test_constraints.py` 及 2026-12-02 数据库只读审计重建。
> - **代码确证**：字段、类型、约束与数据库逐项核验一致。
> - **据代码推断**：原始业务叙事已丢失，依据项目设计目标和代码意图补写。
> - **待产品确认**：无法从现存代码唯一确定的内容，需产品侧补充。

---

## 1. 目标与用户价值

**据代码推断 / 待产品确认**

定义电商智能经营分析 Agent 的 MVP 数据范围：

- 明确第一版经营分析所需的业务实体、字段和约束。
- 防止数据模型超出 MVP 范围膨胀，或引入无法观测的虚构字段。
- 对齐真实数据、公开可采集数据和模拟数据的边界。
- 为后续 EC-003 数据库建模、EC-010～EC-017 CRUD 和 EC-030～EC-036 Agent 分析提供基准。

---

## 2. 业务范围

### 2.1 本次包含

**代码确证**：以下业务实体由 `models_ecommerce.py` 实现，已通过 Migration `e87e0cb945d5` 建表：

- 自有商品（products）
- 商品成本版本（product_costs）
- 订单（orders）
- 订单明细（order_items）
- 商品日粒度经营指标（product_daily_metrics）
- 库存历史快照（inventory_snapshots）
- 促销活动（promotions）+ 促销-商品关联（promotion_products）
- 竞品主体（competitors）
- 竞品商品（competitor_products）+ 竞品-自有商品关联（competitor_product_links）
- 竞品价格历史快照（competitor_snapshots）
- 采集批次（collection_runs）

**代码确证**：每个实体都带有数据来源标识（source_type / source_ref / collected_at）、
模拟数据标识（is_demo）和租户归属（owner_id），构成"真实数据 / 公开数据 / 模拟数据"的三级边界。

### 2.2 本次不包含

- 不重建现有 FastAPI、Agent、RAG、SSE、Checkpointer、Milvus 或前端基础设施。
- 不实现本文件未列出的相邻业务功能。
- 竞品销量、利润、库存等不可观测字段**不进入事实模型**（代码确证：competitor_snapshots 仅含 price、list_price、rating、review_count、status，无销量类字段）。
- 缺失值不等于 0（代码确证：所有指标字段可空，`test_inventory_null_vs_zero_distinct` 验证 NULL 与 0 语义不同）。

---

## 3. 公共字段约定（代码确证）

所有业务表继承 `EcommerceBase`：

| 字段 | 类型 | 约束 | 含义 | 证据状态 |
|---|---|---|---|---|
| id | uuid | PK，uuid4 | 主键 | 代码确证 |
| owner_id | uuid | FK→user.id，NOT NULL，CASCADE，索引 | 租户归属/隔离 | 代码确证 |
| created_at | timestamptz | NOT NULL，默认 now(UTC) | 创建时间 | 代码确证 |
| is_demo | bool | NOT NULL，server_default false | 模拟数据标识 | 代码确证 |
| source_type | varchar(16) | NOT NULL，CHECK | 数据来源类型 | 代码确证 |
| source_ref | varchar(512) | NULL | 来源引用（批次/文件/外部 ID） | 代码确证 |
| collected_at | timestamptz | NULL | 采集时刻 | 代码确证 |

可变表（products、orders、order_items、promotions、competitors、competitor_products）额外有 `updated_at`（timestamptz NOT NULL）。
**快照/事实表（product_costs、product_daily_metrics、inventory_snapshots、collection_runs、competitor_snapshots）无 updated_at，写入后不可变。**（代码确证）

---

## 4. 枚举与常量（代码确证）

| 枚举 | 取值 | 用途 |
|---|---|---|
| SourceType | manual / import / provider / demo | 数据来源 |
| Platform | taobao / tmall / jd / pdd / douyin / xiaohongshu / shopify / other | 电商平台 |
| ProductStatus | active / inactive / archived | 商品状态 |
| OrderStatus | pending_payment / paid / shipped / completed / cancelled / closed / refunded | 订单状态 |
| PromotionStatus | draft / scheduled / active / ended / cancelled | 促销状态 |
| PromotionDiscountType | percent_off / amount_off / fixed_price | 促销折扣类型 |
| SnapshotStatus | ok / missing / error / unsupported | 快照采集状态 |
| CollectionRunStatus | pending / running / succeeded / partial / failed | 采集批次状态 |
| MetricName | revenue / units_sold / orders / visits / conversion_rate / refund_amount | 指标名（第4周证据结构用） |
| EvidenceType | fact / inference / assumption | 证据分级（第4周证据结构用） |

## 5. 指标口径

**代码确证：**
- `conversion_rate` numeric(6,4)，有值时必须 `visits IS NOT NULL AND visits > 0`（CHECK 约束 + 测试验证）。
- `revenue` numeric(12,2)，存不存口径见 product_daily_metrics。
- 金额精度：测试验证 revenue 输入 1234.567 落库为 1234.57、conversion_rate 0.12345 落库为 0.1235（按 scale 四舍五入）。

**待产品确认：**
- `conversion_rate` 的计算定义（orders/visits 还是 units_sold/visits）未在代码中固化。
- `revenue` 是否含退款净额口径未定义（refund_amount 单独成列，口径待确认）。
- `units_sold` 与订单明细 quantity 的对账口径待第2周（EC-015）实现时确认。

---

## 6. 数据字典（按表）

> 以下各表"公共字段"（id/owner_id/created_at/is_demo/source_type/source_ref/collected_at[/updated_at]）不再重复列出，见第 3 节。
> 字段类型格式：数据库类型（SQLModel/Python 类型）。

### 6.1 products（自有商品，可变）

| 字段 | 类型 | 空值 | 键 | 默认 | 索引/唯一 | 含义 | 证据 |
|---|---|---|---|---|---|---|---|
| sku | varchar(128) | NOT NULL | — | — | UNIQUE(owner_id,platform,sku) | SKU 编码 | 代码确证 |
| platform | varchar | NOT NULL | — | — | 同上联合唯一 | 所在平台 | 代码确证 |
| title | varchar(255) | NOT NULL | — | — | — | 商品标题 | 代码确证 |
| category | varchar(128) | NULL | — | — | — | 类目 | 代码确证 |
| status | varchar | NOT NULL | — | active | — | 商品状态 | 代码确证 |
| list_price | numeric(12,2) | NULL | — | — | — | 标价，CHECK≥0 | 代码确证 |
| currency | varchar(3) | NOT NULL | — | CNY | — | 币种 ISO 4217 | 代码确证 |
| sku_code_note | varchar(255) | NULL | — | — | — | SKU 备注 | 据代码推断：跨平台 SKU 对齐说明 |

索引：`ix_products_owner_status(owner_id,status)`；`ix_products_owner_id(owner_id)`。

### 6.2 product_costs（成本版本，不可变）

| 字段 | 类型 | 空值 | 键 | 默认 | 索引/唯一 | 含义 | 证据 |
|---|---|---|---|---|---|---|---|
| product_id | uuid | NOT NULL | FK→products.id CASCADE | — | — | 所属商品 | 代码确证 |
| unit_cost | numeric(12,4) | NOT NULL | — | — | — | 单件成本，CHECK≥0 | 代码确证 |
| currency | varchar(3) | NOT NULL | — | CNY | — | 币种 | 代码确证 |
| effective_from | timestamptz | NOT NULL | — | — | 排他约束成分 | 成本生效起 | 代码确证 |
| effective_to | timestamptz | NULL | — | — | 排他约束成分 | 成本生效止，NULL=开放区间 | 代码确证 |

**排他约束** `excl_product_costs_no_overlap`：`EXCLUDE USING gist (product_id =, tstzrange(effective_from,effective_to,'[)') &&)`——同一商品成本生效区间不重叠（依赖 btree_gist 扩展）。
索引：`ix_product_costs_product_effective(product_id,effective_from)`。

### 6.3 orders（订单，可变）

| 字段 | 类型 | 空值 | 键 | 默认 | 索引/唯一 | 含义 | 证据 |
|---|---|---|---|---|---|---|---|
| order_no | varchar(64) | NOT NULL | — | — | UNIQUE(owner_id,platform,order_no) | 平台订单号 | 代码确证 |
| platform | varchar | NOT NULL | — | — | 同上 | 下单平台 | 代码确证 |
| status | varchar | NOT NULL | — | — | — | 订单状态（7态） | 代码确证 |
| ordered_at | timestamptz | NOT NULL | — | — | — | 下单时间 | 代码确证 |
| paid_at | timestamptz | NULL | — | — | — | 支付时间 | 代码确证 |
| currency | varchar(3) | NOT NULL | — | CNY | — | 币种 | 代码确证 |
| total_amount | numeric(12,2) | NOT NULL | — | — | — | 订单总额，CHECK≥0 | 代码确证 |
| discount_amount | numeric(12,2) | NULL | — | — | — | 优惠金额，CHECK≥0 | 代码确证 |
| refund_amount | numeric(12,2) | NULL | — | — | — | 退款金额，CHECK≥0 | 代码确证 |
| customer_ref | varchar(64) | NULL | — | — | — | 客户引用（脱敏标识） | 据代码推断 |

索引：`ix_orders_owner_ordered_at`、`ix_orders_owner_status`、`ix_orders_owner_id`。

### 6.4 order_items（订单明细，可变）

| 字段 | 类型 | 空值 | 键 | 默认 | 索引/唯一 | 含义 | 证据 |
|---|---|---|---|---|---|---|---|
| order_id | uuid | NOT NULL | FK→orders.id CASCADE | — | — | 所属订单 | 代码确证 |
| product_id | uuid | NOT NULL | FK→products.id **RESTRICT** | — | ix | 商品 | 代码确证 |
| quantity | int | NOT NULL | — | — | — | 数量，CHECK>0 | 代码确证 |
| unit_price | numeric(12,4) | NOT NULL | — | — | — | 成交单价，CHECK≥0 | 代码确证 |
| line_amount | numeric(12,2) | NOT NULL | — | — | — | 行金额，CHECK≥0 | 代码确证 |
| discount_amount | numeric(12,2) | NULL | — | — | — | 行优惠，CHECK≥0 | 代码确证 |
| refund_quantity | int | NULL | — | — | — | 退款数量，CHECK 0≤refund≤quantity | 代码确证 |
| currency | varchar(3) | NOT NULL | — | CNY | — | 币种 | 代码确证 |

索引：`ix_order_items_product(product_id)`、`ix_order_items_owner_id`。

### 6.5 product_daily_metrics（商品日指标，不可变）

| 字段 | 类型 | 空值 | 键 | 默认 | 索引/唯一 | 含义 | 证据 |
|---|---|---|---|---|---|---|---|
| product_id | uuid | NOT NULL | FK→products.id CASCADE | — | UNIQUE(owner_id,product_id,metric_date) | 商品 | 代码确证 |
| metric_date | date | NOT NULL | — | — | 同上 | 业务日 | 代码确证 |
| visits | int | NULL | — | — | — | 访问量，CHECK≥0 | 代码确证 |
| orders | int | NULL | — | — | — | 订单数，CHECK≥0 | 代码确证 |
| units_sold | int | NULL | — | — | — | 销量，CHECK≥0 | 代码确证 |
| revenue | numeric(12,2) | NULL | — | — | — | 销售额 | 代码确证 |
| refund_amount | numeric(12,2) | NULL | — | — | — | 退款金额 | 代码确证 |
| conversion_rate | numeric(6,4) | NULL | — | — | — | 转化率，需 visits>0 | 代码确证 |
| currency | varchar(3) | NOT NULL | — | CNY | — | 币种 | 代码确证 |
| coverage_note | varchar(255) | NULL | — | — | — | 覆盖说明（缺失口径备注） | 据代码推断 |

索引：`ix_pdm_owner_metric_date(owner_id,metric_date)`。

### 6.6 inventory_snapshots（库存快照，不可变）

| 字段 | 类型 | 空值 | 键 | 默认 | 索引/唯一 | 含义 | 证据 |
|---|---|---|---|---|---|---|---|
| product_id | uuid | NOT NULL | FK→products.id CASCADE | — | UNIQUE(owner_id,product_id,observed_at) | 商品 | 代码确证 |
| quantity_on_hand | int | NULL | — | — | — | 库存数量，CHECK≥0；NULL=未知 | 代码确证 |
| observed_at | timestamptz | NOT NULL | — | — | 同上 | 观测时刻 | 代码确证 |
| warehouse | varchar(64) | NULL | — | — | — | 仓库 | 据代码推断 |

索引：`ix_inventory_product_observed(product_id,observed_at)`。

### 6.7 promotions（促销，可变）

| 字段 | 类型 | 空值 | 键 | 默认 | 索引/唯一 | 含义 | 证据 |
|---|---|---|---|---|---|---|---|
| name | varchar(255) | NOT NULL | — | — | — | 活动名 | 代码确证 |
| status | varchar | NOT NULL | — | — | — | 促销状态（5态） | 代码确证 |
| discount_type | varchar | NOT NULL | — | — | — | 折扣类型（3态） | 代码确证 |
| discount_value | numeric(12,2) | NOT NULL | — | — | — | 折扣值，CHECK≥0 | 代码确证 |
| starts_at | timestamptz | NOT NULL | — | — | — | 开始时间 | 代码确证 |
| ends_at | timestamptz | NULL | — | — | — | 结束时间，CHECK>starts_at | 代码确证 |
| description | varchar(1000) | NULL | — | — | — | 描述 | 代码确证 |

索引：`ix_promotions_owner_window(owner_id,starts_at,ends_at)`。

### 6.8 promotion_products（促销-商品关联，纯关联表）

| 字段 | 类型 | 空值 | 键 | 默认 | 索引/唯一 | 含义 | 证据 |
|---|---|---|---|---|---|---|---|
| promotion_id | uuid | NOT NULL | FK→promotions.id CASCADE | — | UNIQUE(promotion_id,product_id) | 促销 | 代码确证 |
| product_id | uuid | NOT NULL | FK→products.id CASCADE | — | 同上 | 商品 | 代码确证 |

（另含 id/owner_id，无 source 系字段。）

### 6.9 competitors（竞品主体，可变）

| 字段 | 类型 | 空值 | 键 | 默认 | 索引/唯一 | 含义 | 证据 |
|---|---|---|---|---|---|---|---|
| name | varchar(255) | NOT NULL | — | — | — | 竞品名（店铺/品牌） | 代码确证 |
| platform | varchar | NOT NULL | — | — | — | 平台 | 代码确证 |
| note | varchar(1000) | NULL | — | — | — | 备注 | 代码确证 |

### 6.10 competitor_products（竞品商品，可变）

| 字段 | 类型 | 空值 | 键 | 默认 | 索引/唯一 | 含义 | 证据 |
|---|---|---|---|---|---|---|---|
| competitor_id | uuid | NOT NULL | FK→competitors.id CASCADE | — | UNIQUE(owner_id,competitor_id,external_id) | 所属竞品 | 代码确证 |
| external_id | varchar(128) | NOT NULL | — | — | 同上 | 平台外部商品 ID | 代码确证 |
| display_name | varchar(255) | NOT NULL | — | — | — | 展示名 | 代码确证 |
| product_url | varchar(1000) | NULL | — | — | — | 商品链接 | 代码确证 |

索引：`ix_competitor_products_competitor(competitor_id)`。
**迁移偏差（代码注释确证）：** 唯一键原设计为 (owner_id, platform, external_id)，实际实现以 competitor_id 代替 platform（本表无 platform 列）。

### 6.11 competitor_product_links（竞品-自有商品关联，纯关联表）

| 字段 | 类型 | 空值 | 键 | 默认 | 索引/唯一 | 含义 | 证据 |
|---|---|---|---|---|---|---|---|
| competitor_product_id | uuid | NOT NULL | FK→competitor_products.id CASCADE | — | UNIQUE(competitor_product_id,product_id) | 竞品商品 | 代码确证 |
| product_id | uuid | NOT NULL | FK→products.id CASCADE | — | 同上 | 自有商品 | 代码确证 |

### 6.12 collection_runs（采集批次，不可变）

| 字段 | 类型 | 空值 | 键 | 默认 | 索引/唯一 | 含义 | 证据 |
|---|---|---|---|---|---|---|---|
| status | varchar | NOT NULL | — | — | — | 批次状态（5态） | 代码确证 |
| started_at | timestamptz | NOT NULL | — | — | — | 开始时间 | 代码确证 |
| finished_at | timestamptz | NULL | — | — | — | 结束时间，CHECK≥started_at | 代码确证 |
| item_total | int | NOT NULL | — | 0 | — | 总条目，CHECK≥0 | 代码确证 |
| item_ok | int | NOT NULL | — | 0 | — | 成功数，CHECK≥0 | 代码确证 |
| item_failed | int | NOT NULL | — | 0 | — | 失败数，CHECK≥0 | 代码确证 |
| error_summary | varchar(1000) | NULL | — | — | — | 错误摘要 | 代码确证 |

CHECK：`item_ok + item_failed ≤ item_total`。索引：`ix_collection_runs_owner_started`。

### 6.13 competitor_snapshots（竞品价格快照，不可变；collected_at 覆写为 NOT NULL）

| 字段 | 类型 | 空值 | 键 | 默认 | 索引/唯一 | 含义 | 证据 |
|---|---|---|---|---|---|---|---|
| competitor_product_id | uuid | NOT NULL | FK→competitor_products.id CASCADE | — | 幂等键成分 | 竞品商品 | 代码确证 |
| collection_run_id | uuid | NULL | FK→collection_runs.id **SET NULL** | — | — | 采集批次 | 代码确证 |
| price | numeric(12,2) | NULL | — | — | — | 实售价，CHECK≥0 | 代码确证 |
| list_price | numeric(12,2) | NULL | — | — | — | 划线价，CHECK≥0 | 代码确证 |
| currency | varchar(3) | NOT NULL | — | CNY | — | 币种 | 代码确证 |
| rating | numeric(3,2) | NULL | — | — | — | 评分，CHECK 0≤x≤5 | 代码确证 |
| review_count | int | NULL | — | — | — | 评论数，CHECK≥0 | 代码确证 |
| status | varchar | NOT NULL | — | — | — | 快照状态（4态） | 代码确证 |
| observed_at | timestamptz | NOT NULL | — | — | 幂等键成分 | 观测时刻 | 代码确证 |
| collected_at | timestamptz | NOT NULL | — | now(UTC) | — | 入库时刻 | 代码确证 |

**幂等键（代码确证，即原 EC-002 §9.4 所指）：**
```
UNIQUE INDEX uq_competitor_snapshots_idempotency
  (owner_id, competitor_product_id, observed_at, source_type, COALESCE(source_ref,''))
```
索引：`ix_competitor_snapshots_product_observed(competitor_product_id,observed_at)`。

---

## 7. 数据来源与管理策略

### 7.1 数据来源（代码确证）

- `source_type`：manual（手工）/ import（CSV 导入）/ provider（数据源适配器）/ demo（演示数据）。
- `is_demo=true` 的行必须可整体识别和清除（演示数据集，对应 EC-016）。
- 第一版数据源不可用时，允许 CSV 导入或明确标注的模拟数据（据代码推断，对应原计划"异常与恢复"条目）。

### 7.2 数据更新（代码确证/推断）

- 可变表：updated_at 随行更新。
- 快照表：不可变，只追加；同键重复写入靠唯一/幂等约束去重。

### 7.3 数据保留期限（待产品确认）

- 代码中无保留策略字段或清理任务，未定义。

### 7.4 敏感字段清单（据代码推断）

- `customer_ref`：客户引用，应保持脱敏标识（长度 64 限制）。
- `product_url`：外部 URL，需防 SSRF（EC-023 导入时校验）。
- 无姓名、地址、明文联系方式字段；`owner_id` 为租户主键，查询必须始终携带。

### 7.5 金额与货币约定（代码确证）

- 金额统一 numeric：售价/金额(12,2)、成本/单价(12,4)。
- `currency` varchar(3)，CHECK `^[A-Z]{3}$`（ISO 4217），默认 CNY。
- **待产品确认**：跨币种换算规则未在代码中定义。

### 7.6 时间与时区约定（代码确证）

- 全部 timestamptz，应用层统一 UTC（`get_datetime_utc`）。
- `metric_date` 为 date 类型，按业务日（**待产品确认**：按平台当地时区还是 UTC 切日）。

---

## 8. 四个端到端演示场景（据现存设计目标恢复的业务叙事）

> ⚠️ 本节为**依据项目设计目标重建**的业务叙事，原始文档文字未找回。

### 场景 1：商品近期销量下降原因分析

- **涉及实体**：product_daily_metrics、orders、order_items、inventory_snapshots、promotions。
- **步骤**：圈定商品和时间窗 → 对比销量/转化率/访问量趋势 → 关联促销结束、竞品降价、库存断货等事实 → 归因输出。
- **Agent 能力**：只读业务查询 Tools + 确定性计算 Services（EC-031/EC-033）+ 证据分级（EvidenceType）。

### 场景 2：竞品价格变化及对自有商品的影响分析

- **涉及实体**：competitors、competitor_products、competitor_snapshots、competitor_product_links、products。
- **步骤**：追踪竞品价格时间序列 → 通过 link 表关联自有商品 → 计算价差和变化点。
- **Agent 能力**：竞品快照查询 + 价差分析（EC-027）。

### 场景 3：根据成本、售价和竞品价格进行跟价决策

- **涉及实体**：product_costs、products.list_price、competitor_snapshots.price。
- **步骤**：按生效区间取当前成本 → 与自有售价、竞品实价对比 → 计算毛利与定价情景。
- **Agent 能力**：成本毛利与定价情景计算（EC-040）。

### 场景 4：定价方案审批与执行

- **涉及实体**：场景 3 产出 + 审批/执行状态机（第5周 EC-041/EC-042，MVP 阶段仅定义必要字段，本 EC-002 范围内未建表）。
- **步骤**：创建审批请求 → 人工批准 → 服务端重新校验 → 受控执行（模拟或授权外部操作）→ 审计留痕。
- **Agent 能力**：审批 API + 重新校验 + 执行审计（EC-041/EC-042/EC-043）。

---

## 9. 测试要求（重建）

评审字段语义、空值（NULL≠0）、重复（唯一/幂等约束）、时间边界（生效区间、业务日）、币种换算（待确认项）和数据新鲜度（source_type/collected_at）。已由 `test_constraints.py` 17 个用例覆盖。

## 10. 验收标准（重建）

数据字典能支撑四个场景（见 §8），且明确真实数据（manual/provider）、公开数据（provider 抓取）和模拟数据（demo）边界（见 §7.1）。
