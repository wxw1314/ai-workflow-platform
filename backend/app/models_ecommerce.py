"""EC-003 电商领域数据模型与数据库约束。

字段契约来源：`plan/01-第1周-盘点与建模/EC-002-电商MVP数据字典.md`。
约定：金额 Decimal/numeric，时间 timestamptz 存 UTC，租户隔离靠 owner_id，
快照类表不可变（无 updated_at），枚举用 VARCHAR + CHECK（不用 PG enum 类型）。
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ExcludeConstraint
from sqlmodel import Field, SQLModel

from app.models import get_datetime_utc


class SourceType(StrEnum):
    manual = "manual"
    import_ = "import"
    provider = "provider"
    demo = "demo"


class Platform(StrEnum):
    taobao = "taobao"
    tmall = "tmall"
    jd = "jd"
    pdd = "pdd"
    douyin = "douyin"
    xiaohongshu = "xiaohongshu"
    shopify = "shopify"
    other = "other"


class ProductStatus(StrEnum):
    active = "active"
    inactive = "inactive"
    archived = "archived"


class OrderStatus(StrEnum):
    pending_payment = "pending_payment"
    paid = "paid"
    shipped = "shipped"
    completed = "completed"
    cancelled = "cancelled"
    closed = "closed"
    refunded = "refunded"


class PromotionStatus(StrEnum):
    draft = "draft"
    scheduled = "scheduled"
    active = "active"
    ended = "ended"
    cancelled = "cancelled"


class PromotionDiscountType(StrEnum):
    percent_off = "percent_off"
    amount_off = "amount_off"
    fixed_price = "fixed_price"


class SnapshotStatus(StrEnum):
    ok = "ok"
    missing = "missing"
    error = "error"
    unsupported = "unsupported"


class CollectionRunStatus(StrEnum):
    pending = "pending"
    running = "running"
    succeeded = "succeeded"
    partial = "partial"
    failed = "failed"


class CompetitorStatus(StrEnum):
    active = "active"
    inactive = "inactive"
    archived = "archived"


class LinkStatus(StrEnum):
    active = "active"
    inactive = "inactive"


class MetricName(StrEnum):
    revenue = "revenue"
    units_sold = "units_sold"
    orders = "orders"
    visits = "visits"
    conversion_rate = "conversion_rate"
    refund_amount = "refund_amount"


class EvidenceType(StrEnum):
    fact = "fact"
    inference = "inference"
    assumption = "assumption"


def enum_column(
    enum_cls: type[StrEnum],
    constraint_name: str,
    default: StrEnum | None = None,
) -> sa.Column:
    """str 枚举 → VARCHAR + CHECK 约束，保留演进空间（不建 PG enum 类型）。"""
    values = [member.value for member in enum_cls]
    length = max(len(value) for value in values)
    return sa.Column(
        sa.Enum(
            enum_cls,
            native_enum=False,
            create_constraint=True,
            name=constraint_name,
            values_callable=lambda _: values,
            length=length,
        ),
        nullable=False,
        default=default,
    )


def currency_column() -> sa.Column:
    return sa.Column(sa.String(3), nullable=False, default="CNY", server_default="CNY")


CURRENCY_FORMAT = "currency ~ '^[A-Z]{3}$'"


class EcommerceBase(SQLModel):
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_id: uuid.UUID = Field(
        foreign_key="user.id",
        nullable=False,
        ondelete="CASCADE",
        index=True,
    )
    created_at: datetime = Field(
        default_factory=get_datetime_utc, nullable=False
    )
    is_demo: bool = Field(
        default=False,
        nullable=False,
        sa_column_kwargs={"server_default": sa.text("false")},
    )
    source_type: SourceType = Field(
        default=SourceType.manual,
        sa_type=sa.Enum(
            SourceType,
            native_enum=False,
            create_constraint=True,
            name="ck_source_type",
            values_callable=lambda _: [member.value for member in SourceType],
            length=16,
        ),
        nullable=False,
    )
    source_ref: str | None = Field(default=None, max_length=512)
    collected_at: datetime | None = Field(default=None)


class MutableEcommerceBase(EcommerceBase):
    updated_at: datetime = Field(
        default_factory=get_datetime_utc, nullable=False
    )


class Product(MutableEcommerceBase, table=True):
    __tablename__ = "products"
    __table_args__ = (
        sa.UniqueConstraint("owner_id", "platform", "sku", name="uq_products_owner_platform_sku"),
        # 供 promotion_products 复合外键引用，保证关联行 owner 与商品一致
        sa.UniqueConstraint("id", "owner_id", name="uq_products_id_owner"),
        sa.CheckConstraint("list_price IS NULL OR list_price >= 0", name="ck_products_list_price_non_negative"),
        sa.CheckConstraint(CURRENCY_FORMAT, name="ck_products_currency_format"),
        sa.Index("ix_products_owner_status", "owner_id", "status"),
    )

    sku: str = Field(max_length=128, nullable=False)
    platform: Platform = Field(sa_column=enum_column(Platform, "ck_products_platform"))
    title: str = Field(max_length=255, nullable=False)
    category: str | None = Field(default=None, max_length=128)
    status: ProductStatus = Field(
        sa_column=enum_column(ProductStatus, "ck_products_status", ProductStatus.active)
    )
    list_price: Decimal | None = Field(default=None, max_digits=12, decimal_places=2)
    currency: str = Field(sa_column=currency_column())
    sku_code_note: str | None = Field(default=None, max_length=255)


class ProductCost(EcommerceBase, table=True):
    """成本版本。同一商品生效区间不重叠，由排他约束保证。"""

    __tablename__ = "product_costs"
    __table_args__ = (
        sa.CheckConstraint("unit_cost >= 0", name="ck_product_costs_unit_cost_non_negative"),
        sa.CheckConstraint(
            "effective_to IS NULL OR effective_to > effective_from",
            name="ck_product_costs_effective_range",
        ),
        sa.CheckConstraint(CURRENCY_FORMAT, name="ck_product_costs_currency_format"),
        ExcludeConstraint(
            ("product_id", "="),
            (sa.text("tstzrange(effective_from, effective_to, '[)')"), "&&"),
            name="excl_product_costs_no_overlap",
        ),
        sa.Index("ix_product_costs_product_effective", "product_id", "effective_from"),
    )

    product_id: uuid.UUID = Field(
        foreign_key="products.id", nullable=False, ondelete="CASCADE"
    )
    unit_cost: Decimal = Field(max_digits=12, decimal_places=4)
    currency: str = Field(sa_column=currency_column())
    effective_from: datetime = Field(nullable=False)
    effective_to: datetime | None = Field(default=None)


class Order(MutableEcommerceBase, table=True):
    __tablename__ = "orders"
    __table_args__ = (
        sa.UniqueConstraint(
            "owner_id", "platform", "order_no", name="uq_orders_owner_platform_order_no"
        ),
        sa.CheckConstraint("total_amount >= 0", name="ck_orders_total_amount_non_negative"),
        sa.CheckConstraint(
            "discount_amount IS NULL OR discount_amount >= 0",
            name="ck_orders_discount_non_negative",
        ),
        sa.CheckConstraint(
            "refund_amount IS NULL OR refund_amount >= 0",
            name="ck_orders_refund_non_negative",
        ),
        sa.CheckConstraint(CURRENCY_FORMAT, name="ck_orders_currency_format"),
        sa.Index("ix_orders_owner_ordered_at", "owner_id", "ordered_at"),
        sa.Index("ix_orders_owner_status", "owner_id", "status"),
    )

    order_no: str = Field(max_length=64, nullable=False)
    platform: Platform = Field(sa_column=enum_column(Platform, "ck_orders_platform"))
    status: OrderStatus = Field(sa_column=enum_column(OrderStatus, "ck_orders_status"))
    ordered_at: datetime = Field(nullable=False)
    paid_at: datetime | None = Field(default=None)
    currency: str = Field(sa_column=currency_column())
    total_amount: Decimal = Field(max_digits=12, decimal_places=2)
    discount_amount: Decimal | None = Field(default=None, max_digits=12, decimal_places=2)
    refund_amount: Decimal | None = Field(default=None, max_digits=12, decimal_places=2)
    customer_ref: str | None = Field(default=None, max_length=64)


class OrderItem(MutableEcommerceBase, table=True):
    __tablename__ = "order_items"
    __table_args__ = (
        sa.CheckConstraint("quantity > 0", name="ck_order_items_quantity_positive"),
        sa.CheckConstraint("unit_price >= 0", name="ck_order_items_unit_price_non_negative"),
        sa.CheckConstraint("line_amount >= 0", name="ck_order_items_line_amount_non_negative"),
        sa.CheckConstraint(
            "discount_amount IS NULL OR discount_amount >= 0",
            name="ck_order_items_discount_non_negative",
        ),
        sa.CheckConstraint(
            "refund_quantity IS NULL OR (refund_quantity >= 0 AND refund_quantity <= quantity)",
            name="ck_order_items_refund_quantity_range",
        ),
        sa.CheckConstraint(CURRENCY_FORMAT, name="ck_order_items_currency_format"),
        sa.Index("ix_order_items_product", "product_id"),
    )

    order_id: uuid.UUID = Field(
        foreign_key="orders.id", nullable=False, ondelete="CASCADE"
    )
    product_id: uuid.UUID = Field(
        foreign_key="products.id", nullable=False, ondelete="RESTRICT"
    )
    quantity: int = Field(nullable=False)
    unit_price: Decimal = Field(max_digits=12, decimal_places=4)
    line_amount: Decimal = Field(max_digits=12, decimal_places=2)
    discount_amount: Decimal | None = Field(default=None, max_digits=12, decimal_places=2)
    refund_quantity: int | None = Field(default=None)
    currency: str = Field(sa_column=currency_column())


class ProductDailyMetric(EcommerceBase, table=True):
    """商品 × 业务日的日粒度事实，写入后不原地覆盖。"""

    __tablename__ = "product_daily_metrics"
    __table_args__ = (
        sa.UniqueConstraint(
            "owner_id", "product_id", "metric_date", name="uq_product_daily_metrics_owner_product_date"
        ),
        sa.CheckConstraint("visits IS NULL OR visits >= 0", name="ck_pdm_visits_non_negative"),
        sa.CheckConstraint("orders IS NULL OR orders >= 0", name="ck_pdm_orders_non_negative"),
        sa.CheckConstraint(
            "units_sold IS NULL OR units_sold >= 0", name="ck_pdm_units_sold_non_negative"
        ),
        sa.CheckConstraint(
            "conversion_rate IS NULL OR (visits IS NOT NULL AND visits > 0)",
            name="ck_pdm_conversion_requires_visits",
        ),
        sa.CheckConstraint(CURRENCY_FORMAT, name="ck_pdm_currency_format"),
        sa.Index("ix_pdm_owner_metric_date", "owner_id", "metric_date"),
    )

    product_id: uuid.UUID = Field(
        foreign_key="products.id", nullable=False, ondelete="CASCADE"
    )
    metric_date: date = Field(nullable=False)
    visits: int | None = Field(default=None)
    orders: int | None = Field(default=None)
    units_sold: int | None = Field(default=None)
    revenue: Decimal | None = Field(default=None, max_digits=12, decimal_places=2)
    refund_amount: Decimal | None = Field(default=None, max_digits=12, decimal_places=2)
    conversion_rate: Decimal | None = Field(default=None, max_digits=6, decimal_places=4)
    currency: str = Field(sa_column=currency_column())
    coverage_note: str | None = Field(default=None, max_length=255)


class InventorySnapshot(EcommerceBase, table=True):
    __tablename__ = "inventory_snapshots"
    __table_args__ = (
        sa.UniqueConstraint(
            "owner_id", "product_id", "observed_at",
            name="uq_inventory_snapshots_owner_product_observed",
        ),
        sa.CheckConstraint(
            "quantity_on_hand IS NULL OR quantity_on_hand >= 0",
            name="ck_inventory_quantity_non_negative",
        ),
        sa.Index("ix_inventory_product_observed", "product_id", "observed_at"),
    )

    product_id: uuid.UUID = Field(
        foreign_key="products.id", nullable=False, ondelete="CASCADE"
    )
    quantity_on_hand: int | None = Field(default=None)
    observed_at: datetime = Field(nullable=False)
    warehouse: str | None = Field(default=None, max_length=64)


class Promotion(MutableEcommerceBase, table=True):
    __tablename__ = "promotions"
    __table_args__ = (
        sa.CheckConstraint("discount_value >= 0", name="ck_promotions_discount_value_non_negative"),
        sa.CheckConstraint(
            "ends_at IS NULL OR ends_at > starts_at", name="ck_promotions_time_range"
        ),
        sa.Index("ix_promotions_owner_window", "owner_id", "starts_at", "ends_at"),
        # 供 promotion_products 复合外键引用，保证关联行 owner 与促销一致
        sa.UniqueConstraint("id", "owner_id", name="uq_promotions_id_owner"),
    )

    name: str = Field(max_length=255, nullable=False)
    status: PromotionStatus = Field(
        sa_column=enum_column(PromotionStatus, "ck_promotions_status")
    )
    discount_type: PromotionDiscountType = Field(
        sa_column=enum_column(PromotionDiscountType, "ck_promotions_discount_type")
    )
    discount_value: Decimal = Field(max_digits=12, decimal_places=2)
    starts_at: datetime = Field(nullable=False)
    ends_at: datetime | None = Field(default=None)
    description: str | None = Field(default=None, max_length=1000)


class PromotionProduct(SQLModel, table=True):
    __tablename__ = "promotion_products"
    __table_args__ = (
        sa.UniqueConstraint(
            "promotion_id", "product_id", name="uq_promotion_products_promotion_product"
        ),
        sa.ForeignKeyConstraint(
            ["promotion_id", "owner_id"],
            ["promotions.id", "promotions.owner_id"],
            ondelete="CASCADE",
            name="fk_promotion_products_promotion_owner",
        ),
        sa.ForeignKeyConstraint(
            ["product_id", "owner_id"],
            ["products.id", "products.owner_id"],
            ondelete="CASCADE",
            name="fk_promotion_products_product_owner",
        ),
        sa.Index("ix_promotion_products_product_id", "product_id"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_id: uuid.UUID = Field(
        foreign_key="user.id", nullable=False, ondelete="CASCADE", index=True
    )
    promotion_id: uuid.UUID = Field(nullable=False)
    product_id: uuid.UUID = Field(nullable=False)


class Competitor(MutableEcommerceBase, table=True):
    __tablename__ = "competitors"
    __table_args__ = (
        sa.UniqueConstraint(
            "owner_id", "platform", "name",
            name="uq_competitors_owner_platform_name",
        ),
        # 供 competitor_products 复合外键引用，保证 owner 一致
        sa.UniqueConstraint("id", "owner_id", name="uq_competitors_id_owner"),
    )

    name: str = Field(max_length=255, nullable=False)
    platform: Platform = Field(sa_column=enum_column(Platform, "ck_competitors_platform"))
    note: str | None = Field(default=None, max_length=1000)
    status: CompetitorStatus = Field(
        sa_column=enum_column(
            CompetitorStatus, "ck_competitors_status", CompetitorStatus.active
        )
    )


class CompetitorProduct(MutableEcommerceBase, table=True):
    __tablename__ = "competitor_products"
    __table_args__ = (
        # EC-002 字典写作 (owner_id, platform, external_id)，但本表无 platform 列，
        # 以 competitor_id 代替，见 EC-003-ERD §迁移偏差。
        sa.UniqueConstraint(
            "owner_id", "competitor_id", "external_id",
            name="uq_competitor_products_owner_competitor_external",
        ),
        sa.Index("ix_competitor_products_competitor", "competitor_id"),
        # 供 competitor_product_links 复合外键引用
        sa.UniqueConstraint("id", "owner_id", name="uq_competitor_products_id_owner"),
        sa.ForeignKeyConstraint(
            ["competitor_id", "owner_id"],
            ["competitors.id", "competitors.owner_id"],
            ondelete="CASCADE",
            name="fk_competitor_products_competitor_owner",
        ),
    )

    competitor_id: uuid.UUID = Field(nullable=False)
    external_id: str = Field(max_length=128, nullable=False)
    display_name: str = Field(max_length=255, nullable=False)
    product_url: str | None = Field(default=None, max_length=1000)
    status: CompetitorStatus = Field(
        sa_column=enum_column(
            CompetitorStatus, "ck_competitor_products_status", CompetitorStatus.active
        )
    )


class CompetitorProductLink(SQLModel, table=True):
    __tablename__ = "competitor_product_links"
    __table_args__ = (
        sa.UniqueConstraint(
            "competitor_product_id", "product_id",
            name="uq_competitor_product_links_pair",
        ),
        sa.ForeignKeyConstraint(
            ["competitor_product_id", "owner_id"],
            ["competitor_products.id", "competitor_products.owner_id"],
            ondelete="CASCADE",
            name="fk_competitor_product_links_cp_owner",
        ),
        sa.ForeignKeyConstraint(
            ["product_id", "owner_id"],
            ["products.id", "products.owner_id"],
            ondelete="CASCADE",
            name="fk_competitor_product_links_product_owner",
        ),
        sa.Index("ix_competitor_product_links_product_id", "product_id"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_id: uuid.UUID = Field(
        foreign_key="user.id", nullable=False, ondelete="CASCADE", index=True
    )
    competitor_product_id: uuid.UUID = Field(nullable=False)
    product_id: uuid.UUID = Field(nullable=False)
    status: LinkStatus = Field(
        sa_column=enum_column(
            LinkStatus, "ck_competitor_product_links_status", LinkStatus.active
        )
    )
    created_at: datetime = Field(default_factory=get_datetime_utc, nullable=False)
    updated_at: datetime = Field(default_factory=get_datetime_utc, nullable=False)


class CollectionRun(EcommerceBase, table=True):
    __tablename__ = "collection_runs"
    __table_args__ = (
        sa.CheckConstraint(
            "finished_at IS NULL OR finished_at >= started_at",
            name="ck_collection_runs_time_range",
        ),
        sa.CheckConstraint("item_total >= 0", name="ck_collection_runs_item_total_non_negative"),
        sa.CheckConstraint("item_ok >= 0", name="ck_collection_runs_item_ok_non_negative"),
        sa.CheckConstraint(
            "item_failed >= 0", name="ck_collection_runs_item_failed_non_negative"
        ),
        sa.CheckConstraint(
            "item_ok + item_failed <= item_total",
            name="ck_collection_runs_item_counts_within_total",
        ),
        sa.Index("ix_collection_runs_owner_started", "owner_id", "started_at"),
    )

    status: CollectionRunStatus = Field(
        sa_column=enum_column(CollectionRunStatus, "ck_collection_runs_status")
    )
    started_at: datetime = Field(nullable=False)
    finished_at: datetime | None = Field(default=None)
    item_total: int = Field(
        default=0, nullable=False, sa_column_kwargs={"server_default": sa.text("0")}
    )
    item_ok: int = Field(
        default=0, nullable=False, sa_column_kwargs={"server_default": sa.text("0")}
    )
    item_failed: int = Field(
        default=0, nullable=False, sa_column_kwargs={"server_default": sa.text("0")}
    )
    error_summary: str | None = Field(default=None, max_length=1000)


class CompetitorSnapshot(EcommerceBase, table=True):
    """竞品价格历史快照，不可变。幂等键见 EC-002 §9.4。"""

    __tablename__ = "competitor_snapshots"
    __table_args__ = (
        sa.CheckConstraint("price IS NULL OR price >= 0", name="ck_competitor_snapshots_price_non_negative"),
        sa.CheckConstraint(
            "list_price IS NULL OR list_price >= 0",
            name="ck_competitor_snapshots_list_price_non_negative",
        ),
        sa.CheckConstraint(
            "rating IS NULL OR (rating >= 0 AND rating <= 5)",
            name="ck_competitor_snapshots_rating_range",
        ),
        sa.CheckConstraint(
            "review_count IS NULL OR review_count >= 0",
            name="ck_competitor_snapshots_review_count_non_negative",
        ),
        sa.CheckConstraint(CURRENCY_FORMAT, name="ck_competitor_snapshots_currency_format"),
        # source_ref 可空，唯一索引对 NULL 不去重，用 COALESCE 归一化
        sa.Index(
            "uq_competitor_snapshots_idempotency",
            "owner_id",
            "competitor_product_id",
            "observed_at",
            "source_type",
            sa.text("COALESCE(source_ref, '')"),
            unique=True,
        ),
        sa.Index("ix_competitor_snapshots_product_observed", "competitor_product_id", "observed_at"),
        # EC-021：保证快照 owner 与竞品商品 owner 一致（沿用 EC-014/EC-020 模式）
        sa.ForeignKeyConstraint(
            ["competitor_product_id", "owner_id"],
            ["competitor_products.id", "competitor_products.owner_id"],
            ondelete="CASCADE",
            name="fk_competitor_snapshots_cp_owner",
        ),
    )

    competitor_product_id: uuid.UUID = Field(
        foreign_key="competitor_products.id", nullable=False, ondelete="CASCADE"
    )
    collection_run_id: uuid.UUID | None = Field(
        default=None, foreign_key="collection_runs.id", ondelete="SET NULL"
    )
    price: Decimal | None = Field(default=None, max_digits=12, decimal_places=2)
    list_price: Decimal | None = Field(default=None, max_digits=12, decimal_places=2)
    currency: str = Field(sa_column=currency_column())
    rating: Decimal | None = Field(default=None, max_digits=3, decimal_places=2)
    review_count: int | None = Field(default=None)
    status: SnapshotStatus = Field(
        sa_column=enum_column(SnapshotStatus, "ck_competitor_snapshots_status")
    )
    observed_at: datetime = Field(nullable=False)
    # EC-021：来源页面自身标注的更新时间；来源未提供时为 NULL，不用采集时间代替
    source_updated_at: datetime | None = Field(default=None)
    collected_at: datetime = Field(default_factory=get_datetime_utc, nullable=False)


# EC-023：竞品 CSV 导入批次。只记录元数据与计数，不保存文件内容与逐行明细。
class CompetitorImportBatch(EcommerceBase, table=True):
    __tablename__ = 'competitor_import_batches'
    __table_args__ = (
        sa.CheckConstraint(
            "status IN ('succeeded', 'partial', 'failed')",
            name='ck_competitor_import_batches_status',
        ),
        sa.CheckConstraint(
            'total_rows >= 0 AND inserted >= 0 AND skipped >= 0 AND rejected >= 0',
            name='ck_competitor_import_batches_counts_non_negative',
        ),
        sa.CheckConstraint(
            'inserted + skipped + rejected <= total_rows',
            name='ck_competitor_import_batches_counts_within_total',
        ),
        sa.ForeignKeyConstraint(
            ['competitor_id', 'owner_id'],
            ['competitors.id', 'competitors.owner_id'],
            ondelete='CASCADE',
            name='fk_competitor_import_batches_competitor_owner',
        ),
        sa.Index('ix_competitor_import_batches_owner_created', 'owner_id', 'created_at'),
    )

    competitor_id: uuid.UUID = Field(nullable=False)
    # 净化后的展示用文件名，不用于任何磁盘路径
    filename: str = Field(max_length=255, nullable=False)
    file_sha256: str = Field(max_length=64, nullable=False)
    status: str = Field(max_length=16, nullable=False)
    total_rows: int = Field(
        default=0, nullable=False, sa_column_kwargs={'server_default': sa.text('0')}
    )
    inserted: int = Field(
        default=0, nullable=False, sa_column_kwargs={'server_default': sa.text('0')}
    )
    skipped: int = Field(
        default=0, nullable=False, sa_column_kwargs={'server_default': sa.text('0')}
    )
    rejected: int = Field(
        default=0, nullable=False, sa_column_kwargs={'server_default': sa.text('0')}
    )


class PricingFeeType(StrEnum):
    """定价费用类型；与 pricing_fee_configs.fee_type 的 CHECK 值一致。"""

    platform_commission = "platform_commission"
    tax = "tax"
    shipping = "shipping"
    other = "other"


class PricingFeeConfig(EcommerceBase, table=True):
    """定价费用配置（EC-040）。

    费用以配置形式落库，供定价情景计算叠加：
    - rate：按售价的比例费用（如平台佣金率），可空。
    - fixed_amount：每单固定费用（如快递费），可空；必须带币种。
    - 同一商品/平台允许同类型多条并存，计算时全部叠加，不静默合并。
    - product_id 为空表示平台级默认费用；platform 为空表示不限平台。
    """

    __tablename__ = "pricing_fee_configs"
    __table_args__ = (
        sa.CheckConstraint(
            "rate IS NOT NULL OR fixed_amount IS NOT NULL",
            name="ck_pricing_fee_configs_amount_present",
        ),
        sa.CheckConstraint(
            "(fixed_amount IS NULL) OR (fixed_amount IS NOT NULL AND fee_currency IS NOT NULL)",
            name="ck_pricing_fee_configs_fixed_requires_currency",
        ),
        sa.CheckConstraint(
            "rate IS NULL OR (rate >= 0 AND rate <= 1)",
            name="ck_pricing_fee_configs_rate_range",
        ),
        sa.CheckConstraint(
            "fixed_amount IS NULL OR fixed_amount >= 0",
            name="ck_pricing_fee_configs_fixed_non_negative",
        ),
        sa.CheckConstraint(
            "effective_to IS NULL OR effective_to > effective_from",
            name="ck_pricing_fee_configs_effective_range",
        ),
        sa.CheckConstraint(
            "fee_currency IS NULL OR fee_currency ~ '^[A-Z]{3}$'",
            name="ck_pricing_fee_configs_currency_format",
        ),
        sa.CheckConstraint(
            "fee_type IN ('platform_commission', 'tax', 'shipping', 'other')",
            name="ck_pricing_fee_configs_fee_type",
        ),
        sa.CheckConstraint(
            "product_id IS NOT NULL OR platform IS NOT NULL",
            name="ck_pricing_fee_configs_scope_present",
        ),
        # owner 与所引用商品必须属于同一租户；product_id 为 NULL（平台级费用）时
        # MATCH SIMPLE 语义下该外键不生效，正好符合预期。
        sa.ForeignKeyConstraint(
            ["product_id", "owner_id"],
            ["products.id", "products.owner_id"],
            ondelete="CASCADE",
            name="fk_pricing_fee_configs_product_owner",
        ),
        # 去重：同一 owner/商品/平台/费用类型/label/生效时间只允许一条，
        # 防止重复提交把同一笔费用叠加两次。NULLS NOT DISTINCT 让 platform 级
        # 费用（product_id 为 NULL）同样受约束，普通唯一约束会把多个 NULL 视为互异。
        sa.Index(
            "uq_pricing_fee_configs_dedup",
            "owner_id",
            "product_id",
            "platform",
            "fee_type",
            "label",
            "effective_from",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        sa.Index("ix_pricing_fee_configs_owner_effective", "owner_id", "effective_from"),
        sa.Index("ix_pricing_fee_configs_owner_product", "owner_id", "product_id"),
    )

    product_id: uuid.UUID | None = Field(
        default=None, foreign_key="products.id", ondelete="CASCADE"
    )
    platform: Platform | None = Field(
        default=None, sa_column=enum_column(Platform, "ck_pricing_fee_configs_platform")
    )
    fee_type: str = Field(max_length=32, nullable=False)
    rate: Decimal | None = Field(default=None, max_digits=6, decimal_places=6)
    fixed_amount: Decimal | None = Field(default=None, max_digits=12, decimal_places=2)
    fee_currency: str | None = Field(default=None, max_length=3)
    label: str | None = Field(default=None, max_length=128)
    # 费用口径说明，随定价结果透传，保证可复算
    source_note: str = Field(max_length=500, nullable=False)
    effective_from: datetime = Field(nullable=False)
    effective_to: datetime | None = Field(default=None)


# ---------------------------------------------------------------------------
# EC-044  监控任务与规则配置
# ---------------------------------------------------------------------------


class MonitoringTaskType(StrEnum):
    price_monitor = "price_monitor"
    metric_monitor = "metric_monitor"


class MonitoringTaskStatus(StrEnum):
    active = "active"
    paused = "paused"


class MonitoringTaskRunStatus(StrEnum):
    running = "running"
    succeeded = "succeeded"
    failed = "failed"
    skipped = "skipped"


class MonitoringTask(SQLModel, table=True):
    """监控任务配置（EC-044）。

    - task_type=price_monitor：target_id 指向 competitor_products.id。
    - task_type=metric_monitor：target_id 指向 products.id。
    - frequency_minutes：15（最小）～ 1440（最大，即每天一次）。
    - threshold_config：JSON，可选告警阈值；结构由调用方校验，此处不解析。
    - config_version：乐观锁，配置变更时 +1；并发修改时保证只有一个成功。
    """

    __tablename__ = "monitoring_tasks"
    __table_args__ = (
        sa.CheckConstraint(
            "frequency_minutes >= 15 AND frequency_minutes <= 1440",
            name="ck_monitoring_tasks_frequency_range",
        ),
        sa.CheckConstraint(
            "config_version >= 1",
            name="ck_monitoring_tasks_config_version_positive",
        ),
        sa.CheckConstraint(
            "name <> ''",
            name="ck_monitoring_tasks_name_nonempty",
        ),
        sa.UniqueConstraint("id", "owner_id", name="uq_monitoring_tasks_id_owner"),
        sa.Index("ix_monitoring_tasks_owner_status", "owner_id", "status"),
        sa.Index("ix_monitoring_tasks_owner_next_run", "owner_id", "next_run_at"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_id: uuid.UUID = Field(
        foreign_key="user.id",
        nullable=False,
        ondelete="CASCADE",
        index=True,
    )
    task_type: MonitoringTaskType = Field(
        sa_column=enum_column(MonitoringTaskType, "ck_monitoring_tasks_task_type")
    )
    target_id: uuid.UUID = Field(nullable=False)
    name: str = Field(max_length=200, nullable=False)
    status: MonitoringTaskStatus = Field(
        sa_column=enum_column(
            MonitoringTaskStatus,
            "ck_monitoring_tasks_status",
            MonitoringTaskStatus.active,
        )
    )
    frequency_minutes: int = Field(nullable=False)
    threshold_config: dict | None = Field(
        default=None,
        sa_column=sa.Column("threshold_config", sa.JSON, nullable=True),
    )
    config_version: int = Field(
        default=1,
        nullable=False,
        sa_column_kwargs={"server_default": sa.text("1")},
    )
    last_run_at: datetime | None = Field(default=None)
    next_run_at: datetime | None = Field(default=None)
    created_at: datetime = Field(default_factory=get_datetime_utc, nullable=False)
    updated_at: datetime = Field(default_factory=get_datetime_utc, nullable=False)


class MonitoringTaskRun(SQLModel, table=True):
    """监控任务单次运行记录（EC-044）。

    owner_id 冗余存储，使租户过滤无需 JOIN。
    result_summary 截断至 500 字符，不落密钥或响应体。
    """

    __tablename__ = "monitoring_task_runs"
    __table_args__ = (
        sa.CheckConstraint(
            "finished_at IS NULL OR finished_at >= triggered_at",
            name="ck_monitoring_task_runs_finished_after_triggered",
        ),
        sa.ForeignKeyConstraint(
            ["task_id", "owner_id"],
            ["monitoring_tasks.id", "monitoring_tasks.owner_id"],
            ondelete="CASCADE",
            name="fk_monitoring_task_runs_task_owner",
        ),
        sa.Index("ix_monitoring_task_runs_task_triggered", "task_id", "triggered_at"),
        sa.Index("ix_monitoring_task_runs_owner_triggered", "owner_id", "triggered_at"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    task_id: uuid.UUID = Field(nullable=False)
    owner_id: uuid.UUID = Field(
        foreign_key="user.id",
        nullable=False,
        ondelete="CASCADE",
        index=True,
    )
    status: MonitoringTaskRunStatus = Field(
        sa_column=enum_column(
            MonitoringTaskRunStatus,
            "ck_monitoring_task_runs_status",
            MonitoringTaskRunStatus.running,
        )
    )
    triggered_at: datetime = Field(default_factory=get_datetime_utc, nullable=False)
    finished_at: datetime | None = Field(default=None)
    result_summary: str | None = Field(default=None, max_length=500)


# ---------------------------------------------------------------------------
# EC-045  异常预警与通知发送
# ---------------------------------------------------------------------------


class AlertSeverity(StrEnum):
    info = "info"
    warning = "warning"
    critical = "critical"


class AlertStatus(StrEnum):
    open = "open"
    acknowledged = "acknowledged"
    resolved = "resolved"


class NotificationChannel(StrEnum):
    in_app = "in_app"
    simulated = "simulated"


class NotificationStatus(StrEnum):
    pending = "pending"
    sent = "sent"
    failed = "failed"
    skipped = "skipped"


class Alert(SQLModel, table=True):
    """异常告警记录（EC-045）。

    - 同 (owner_id, task_id, rule_key) 且 status=open 时去重合并。
    - evidence JSONB：敏感键值落库前脱敏为 [REDACTED]。
    - occurrence_count：同一 open 告警重复触发累计次数。
    """

    __tablename__ = "alerts"
    __table_args__ = (
        sa.CheckConstraint(
            "rule_key <> ''",
            name="ck_alerts_rule_key_nonempty",
        ),
        sa.CheckConstraint(
            "occurrence_count >= 1",
            name="ck_alerts_occurrence_count_positive",
        ),
        sa.Index("ix_alerts_owner_status", "owner_id", "status"),
        sa.Index("ix_alerts_owner_created", "owner_id", "created_at"),
        sa.Index("ix_alerts_task_rule", "task_id", "rule_key"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_id: uuid.UUID = Field(
        foreign_key="user.id",
        nullable=False,
        ondelete="CASCADE",
        index=True,
    )
    task_id: uuid.UUID = Field(
        foreign_key="monitoring_tasks.id",
        nullable=False,
        ondelete="CASCADE",
        index=True,
    )
    rule_key: str = Field(max_length=64, nullable=False)
    severity: AlertSeverity = Field(
        sa_column=enum_column(AlertSeverity, "ck_alerts_severity")
    )
    status: AlertStatus = Field(
        sa_column=enum_column(AlertStatus, "ck_alerts_status", AlertStatus.open)
    )
    evidence: dict | None = Field(
        default=None,
        sa_column=sa.Column("evidence", sa.JSON, nullable=True),
    )
    occurrence_count: int = Field(
        default=1,
        nullable=False,
        sa_column_kwargs={"server_default": sa.text("1")},
    )
    last_seen_at: datetime = Field(default_factory=get_datetime_utc, nullable=False)
    acknowledged_at: datetime | None = Field(default=None)
    resolved_at: datetime | None = Field(default=None)
    created_at: datetime = Field(default_factory=get_datetime_utc, nullable=False)


class NotificationRecipient(SQLModel, table=True):
    """通知收件人白名单（EC-045）。

    - address 格式由 Service 层校验，不在数据库层做格式 CHECK（避免正则维护）。
    - is_active=False 时不再发送通知，但保留历史记录。
    """

    __tablename__ = "notification_recipients"
    __table_args__ = (
        sa.UniqueConstraint("owner_id", "channel", "address", name="uq_notification_recipients_owner_channel_address"),
        sa.Index("ix_notification_recipients_owner", "owner_id"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_id: uuid.UUID = Field(
        foreign_key="user.id",
        nullable=False,
        ondelete="CASCADE",
        index=True,
    )
    channel: NotificationChannel = Field(
        sa_column=enum_column(NotificationChannel, "ck_notification_recipients_channel")
    )
    address: str = Field(max_length=320, nullable=False)
    is_active: bool = Field(
        default=True,
        nullable=False,
        sa_column_kwargs={"server_default": sa.text("true")},
    )
    created_at: datetime = Field(default_factory=get_datetime_utc, nullable=False)


class NotificationLog(SQLModel, table=True):
    """通知发送记录（EC-045）。只追加，不可修改。

    - status=skipped 表示频率限制命中，未实际发送。
    - rendered_subject 控制字符已转义，不含裸换行/回车。
    """

    __tablename__ = "notification_logs"
    __table_args__ = (
        sa.Index("ix_notification_logs_alert", "alert_id", "created_at"),
        sa.Index("ix_notification_logs_recipient", "recipient_id", "created_at"),
        sa.Index("ix_notification_logs_owner_created", "owner_id", "created_at"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_id: uuid.UUID = Field(
        foreign_key="user.id",
        nullable=False,
        ondelete="CASCADE",
        index=True,
    )
    alert_id: uuid.UUID = Field(
        foreign_key="alerts.id",
        nullable=False,
        ondelete="CASCADE",
        index=True,
    )
    recipient_id: uuid.UUID = Field(
        foreign_key="notification_recipients.id",
        nullable=False,
        ondelete="CASCADE",
        index=True,
    )
    channel: NotificationChannel = Field(
        sa_column=enum_column(NotificationChannel, "ck_notification_logs_channel")
    )
    template_key: str = Field(max_length=64, nullable=False)
    rendered_subject: str | None = Field(default=None, max_length=200)
    status: NotificationStatus = Field(
        sa_column=enum_column(NotificationStatus, "ck_notification_logs_status", NotificationStatus.pending)
    )
    error_message: str | None = Field(default=None, max_length=500)
    sent_at: datetime | None = Field(default=None)
    created_at: datetime = Field(default_factory=get_datetime_utc, nullable=False)
