"""add ecommerce tables

Revision ID: e87e0cb945d5
Revises: b3f1c2d4e5a6
Create Date: 2026-12-01 17:00:25.349114

EC-003 电商领域 13 张表。由 autogenerate 起草后手工调整：
- 移除 autogenerate 误检的 langgraph checkpoint 表删除（这些表由运行时创建，不在 SQLModel 模型中）
- 增加 btree_gist 扩展，供 product_costs 生效区间排他约束使用
"""
from alembic import op
import sqlalchemy as sa
import sqlmodel.sql.sqltypes
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = 'e87e0cb945d5'
down_revision = 'b3f1c2d4e5a6'
branch_labels = None
depends_on = None


def upgrade():
    # 排他约束依赖 btree_gist；扩展幂等安装，downgrade 不卸载（可能被其他对象使用）
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    op.create_table('collection_runs',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('owner_id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('source_type', sa.Enum('manual', 'import', 'provider', 'demo', name='ck_source_type', native_enum=False, create_constraint=True, length=16), nullable=False),
    sa.Column('source_ref', sqlmodel.sql.sqltypes.AutoString(length=512), nullable=True),
    sa.Column('collected_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
    sa.Column('status', sa.Enum('pending', 'running', 'succeeded', 'partial', 'failed', name='ck_collection_runs_status', native_enum=False, create_constraint=True), nullable=False),
    sa.Column('started_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.Column('finished_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
    sa.Column('item_total', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('item_ok', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('item_failed', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('error_summary', sqlmodel.sql.sqltypes.AutoString(length=1000), nullable=True),
    sa.CheckConstraint('finished_at IS NULL OR finished_at >= started_at', name='ck_collection_runs_time_range'),
    sa.CheckConstraint('item_failed >= 0', name='ck_collection_runs_item_failed_non_negative'),
    sa.CheckConstraint('item_ok + item_failed <= item_total', name='ck_collection_runs_item_counts_within_total'),
    sa.CheckConstraint('item_ok >= 0', name='ck_collection_runs_item_ok_non_negative'),
    sa.CheckConstraint('item_total >= 0', name='ck_collection_runs_item_total_non_negative'),
    sa.ForeignKeyConstraint(['owner_id'], ['user.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_collection_runs_owner_id'), 'collection_runs', ['owner_id'], unique=False)
    op.create_index('ix_collection_runs_owner_started', 'collection_runs', ['owner_id', 'started_at'], unique=False)
    op.create_table('competitors',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('owner_id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('source_type', sa.Enum('manual', 'import', 'provider', 'demo', name='ck_source_type', native_enum=False, create_constraint=True, length=16), nullable=False),
    sa.Column('source_ref', sqlmodel.sql.sqltypes.AutoString(length=512), nullable=True),
    sa.Column('collected_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
    sa.Column('updated_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.Column('name', sqlmodel.sql.sqltypes.AutoString(length=255), nullable=False),
    sa.Column('platform', sa.Enum('taobao', 'tmall', 'jd', 'pdd', 'douyin', 'xiaohongshu', 'shopify', 'other', name='ck_competitors_platform', native_enum=False, create_constraint=True), nullable=False),
    sa.Column('note', sqlmodel.sql.sqltypes.AutoString(length=1000), nullable=True),
    sa.ForeignKeyConstraint(['owner_id'], ['user.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_competitors_owner_id'), 'competitors', ['owner_id'], unique=False)
    op.create_table('orders',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('owner_id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('source_type', sa.Enum('manual', 'import', 'provider', 'demo', name='ck_source_type', native_enum=False, create_constraint=True, length=16), nullable=False),
    sa.Column('source_ref', sqlmodel.sql.sqltypes.AutoString(length=512), nullable=True),
    sa.Column('collected_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
    sa.Column('updated_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.Column('order_no', sqlmodel.sql.sqltypes.AutoString(length=64), nullable=False),
    sa.Column('platform', sa.Enum('taobao', 'tmall', 'jd', 'pdd', 'douyin', 'xiaohongshu', 'shopify', 'other', name='ck_orders_platform', native_enum=False, create_constraint=True), nullable=False),
    sa.Column('status', sa.Enum('pending_payment', 'paid', 'shipped', 'completed', 'cancelled', 'closed', 'refunded', name='ck_orders_status', native_enum=False, create_constraint=True), nullable=False),
    sa.Column('ordered_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.Column('paid_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
    sa.Column('currency', sa.String(length=3), server_default='CNY', nullable=False),
    sa.Column('total_amount', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('discount_amount', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('refund_amount', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('customer_ref', sqlmodel.sql.sqltypes.AutoString(length=64), nullable=True),
    sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name='ck_orders_currency_format'),
    sa.CheckConstraint('discount_amount IS NULL OR discount_amount >= 0', name='ck_orders_discount_non_negative'),
    sa.CheckConstraint('refund_amount IS NULL OR refund_amount >= 0', name='ck_orders_refund_non_negative'),
    sa.CheckConstraint('total_amount >= 0', name='ck_orders_total_amount_non_negative'),
    sa.ForeignKeyConstraint(['owner_id'], ['user.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('owner_id', 'platform', 'order_no', name='uq_orders_owner_platform_order_no')
    )
    op.create_index(op.f('ix_orders_owner_id'), 'orders', ['owner_id'], unique=False)
    op.create_index('ix_orders_owner_ordered_at', 'orders', ['owner_id', 'ordered_at'], unique=False)
    op.create_index('ix_orders_owner_status', 'orders', ['owner_id', 'status'], unique=False)
    op.create_table('products',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('owner_id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('source_type', sa.Enum('manual', 'import', 'provider', 'demo', name='ck_source_type', native_enum=False, create_constraint=True, length=16), nullable=False),
    sa.Column('source_ref', sqlmodel.sql.sqltypes.AutoString(length=512), nullable=True),
    sa.Column('collected_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
    sa.Column('updated_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.Column('sku', sqlmodel.sql.sqltypes.AutoString(length=128), nullable=False),
    sa.Column('platform', sa.Enum('taobao', 'tmall', 'jd', 'pdd', 'douyin', 'xiaohongshu', 'shopify', 'other', name='ck_products_platform', native_enum=False, create_constraint=True), nullable=False),
    sa.Column('title', sqlmodel.sql.sqltypes.AutoString(length=255), nullable=False),
    sa.Column('category', sqlmodel.sql.sqltypes.AutoString(length=128), nullable=True),
    sa.Column('status', sa.Enum('active', 'inactive', 'archived', name='ck_products_status', native_enum=False, create_constraint=True), nullable=False),
    sa.Column('list_price', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('currency', sa.String(length=3), server_default='CNY', nullable=False),
    sa.Column('sku_code_note', sqlmodel.sql.sqltypes.AutoString(length=255), nullable=True),
    sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name='ck_products_currency_format'),
    sa.CheckConstraint('list_price IS NULL OR list_price >= 0', name='ck_products_list_price_non_negative'),
    sa.ForeignKeyConstraint(['owner_id'], ['user.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('owner_id', 'platform', 'sku', name='uq_products_owner_platform_sku')
    )
    op.create_index(op.f('ix_products_owner_id'), 'products', ['owner_id'], unique=False)
    op.create_index('ix_products_owner_status', 'products', ['owner_id', 'status'], unique=False)
    op.create_table('promotions',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('owner_id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('source_type', sa.Enum('manual', 'import', 'provider', 'demo', name='ck_source_type', native_enum=False, create_constraint=True, length=16), nullable=False),
    sa.Column('source_ref', sqlmodel.sql.sqltypes.AutoString(length=512), nullable=True),
    sa.Column('collected_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
    sa.Column('updated_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.Column('name', sqlmodel.sql.sqltypes.AutoString(length=255), nullable=False),
    sa.Column('status', sa.Enum('draft', 'scheduled', 'active', 'ended', 'cancelled', name='ck_promotions_status', native_enum=False, create_constraint=True), nullable=False),
    sa.Column('discount_type', sa.Enum('percent_off', 'amount_off', 'fixed_price', name='ck_promotions_discount_type', native_enum=False, create_constraint=True), nullable=False),
    sa.Column('discount_value', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('starts_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.Column('ends_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
    sa.Column('description', sqlmodel.sql.sqltypes.AutoString(length=1000), nullable=True),
    sa.CheckConstraint('discount_value >= 0', name='ck_promotions_discount_value_non_negative'),
    sa.CheckConstraint('ends_at IS NULL OR ends_at > starts_at', name='ck_promotions_time_range'),
    sa.ForeignKeyConstraint(['owner_id'], ['user.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_promotions_owner_id'), 'promotions', ['owner_id'], unique=False)
    op.create_index('ix_promotions_owner_window', 'promotions', ['owner_id', 'starts_at', 'ends_at'], unique=False)
    op.create_table('competitor_products',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('owner_id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('source_type', sa.Enum('manual', 'import', 'provider', 'demo', name='ck_source_type', native_enum=False, create_constraint=True, length=16), nullable=False),
    sa.Column('source_ref', sqlmodel.sql.sqltypes.AutoString(length=512), nullable=True),
    sa.Column('collected_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
    sa.Column('updated_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.Column('competitor_id', sa.Uuid(), nullable=False),
    sa.Column('external_id', sqlmodel.sql.sqltypes.AutoString(length=128), nullable=False),
    sa.Column('display_name', sqlmodel.sql.sqltypes.AutoString(length=255), nullable=False),
    sa.Column('product_url', sqlmodel.sql.sqltypes.AutoString(length=1000), nullable=True),
    sa.ForeignKeyConstraint(['competitor_id'], ['competitors.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['owner_id'], ['user.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('owner_id', 'competitor_id', 'external_id', name='uq_competitor_products_owner_competitor_external')
    )
    op.create_index('ix_competitor_products_competitor', 'competitor_products', ['competitor_id'], unique=False)
    op.create_index(op.f('ix_competitor_products_owner_id'), 'competitor_products', ['owner_id'], unique=False)
    op.create_table('inventory_snapshots',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('owner_id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('source_type', sa.Enum('manual', 'import', 'provider', 'demo', name='ck_source_type', native_enum=False, create_constraint=True, length=16), nullable=False),
    sa.Column('source_ref', sqlmodel.sql.sqltypes.AutoString(length=512), nullable=True),
    sa.Column('collected_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
    sa.Column('product_id', sa.Uuid(), nullable=False),
    sa.Column('quantity_on_hand', sa.Integer(), nullable=True),
    sa.Column('observed_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.Column('warehouse', sqlmodel.sql.sqltypes.AutoString(length=64), nullable=True),
    sa.CheckConstraint('quantity_on_hand IS NULL OR quantity_on_hand >= 0', name='ck_inventory_quantity_non_negative'),
    sa.ForeignKeyConstraint(['owner_id'], ['user.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['product_id'], ['products.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('owner_id', 'product_id', 'observed_at', name='uq_inventory_snapshots_owner_product_observed')
    )
    op.create_index('ix_inventory_product_observed', 'inventory_snapshots', ['product_id', 'observed_at'], unique=False)
    op.create_index(op.f('ix_inventory_snapshots_owner_id'), 'inventory_snapshots', ['owner_id'], unique=False)
    op.create_table('order_items',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('owner_id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('source_type', sa.Enum('manual', 'import', 'provider', 'demo', name='ck_source_type', native_enum=False, create_constraint=True, length=16), nullable=False),
    sa.Column('source_ref', sqlmodel.sql.sqltypes.AutoString(length=512), nullable=True),
    sa.Column('collected_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
    sa.Column('updated_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.Column('order_id', sa.Uuid(), nullable=False),
    sa.Column('product_id', sa.Uuid(), nullable=False),
    sa.Column('quantity', sa.Integer(), nullable=False),
    sa.Column('unit_price', sa.Numeric(precision=12, scale=4), nullable=False),
    sa.Column('line_amount', sa.Numeric(precision=12, scale=2), nullable=False),
    sa.Column('discount_amount', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('refund_quantity', sa.Integer(), nullable=True),
    sa.Column('currency', sa.String(length=3), server_default='CNY', nullable=False),
    sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name='ck_order_items_currency_format'),
    sa.CheckConstraint('discount_amount IS NULL OR discount_amount >= 0', name='ck_order_items_discount_non_negative'),
    sa.CheckConstraint('line_amount >= 0', name='ck_order_items_line_amount_non_negative'),
    sa.CheckConstraint('quantity > 0', name='ck_order_items_quantity_positive'),
    sa.CheckConstraint('refund_quantity IS NULL OR (refund_quantity >= 0 AND refund_quantity <= quantity)', name='ck_order_items_refund_quantity_range'),
    sa.CheckConstraint('unit_price >= 0', name='ck_order_items_unit_price_non_negative'),
    sa.ForeignKeyConstraint(['order_id'], ['orders.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['owner_id'], ['user.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['product_id'], ['products.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_order_items_owner_id'), 'order_items', ['owner_id'], unique=False)
    op.create_index('ix_order_items_product', 'order_items', ['product_id'], unique=False)
    op.create_table('product_costs',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('owner_id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('source_type', sa.Enum('manual', 'import', 'provider', 'demo', name='ck_source_type', native_enum=False, create_constraint=True, length=16), nullable=False),
    sa.Column('source_ref', sqlmodel.sql.sqltypes.AutoString(length=512), nullable=True),
    sa.Column('collected_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
    sa.Column('product_id', sa.Uuid(), nullable=False),
    sa.Column('unit_cost', sa.Numeric(precision=12, scale=4), nullable=False),
    sa.Column('currency', sa.String(length=3), server_default='CNY', nullable=False),
    sa.Column('effective_from', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.Column('effective_to', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
    postgresql.ExcludeConstraint((sa.column('product_id'), '='), (sa.text("tstzrange(effective_from, effective_to, '[)')"), '&&'), using='gist', name='excl_product_costs_no_overlap'),
    sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name='ck_product_costs_currency_format'),
    sa.CheckConstraint('effective_to IS NULL OR effective_to > effective_from', name='ck_product_costs_effective_range'),
    sa.CheckConstraint('unit_cost >= 0', name='ck_product_costs_unit_cost_non_negative'),
    sa.ForeignKeyConstraint(['owner_id'], ['user.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['product_id'], ['products.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_product_costs_owner_id'), 'product_costs', ['owner_id'], unique=False)
    op.create_index('ix_product_costs_product_effective', 'product_costs', ['product_id', 'effective_from'], unique=False)
    op.create_table('product_daily_metrics',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('owner_id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('source_type', sa.Enum('manual', 'import', 'provider', 'demo', name='ck_source_type', native_enum=False, create_constraint=True, length=16), nullable=False),
    sa.Column('source_ref', sqlmodel.sql.sqltypes.AutoString(length=512), nullable=True),
    sa.Column('collected_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
    sa.Column('product_id', sa.Uuid(), nullable=False),
    sa.Column('metric_date', sa.Date(), nullable=False),
    sa.Column('visits', sa.Integer(), nullable=True),
    sa.Column('orders', sa.Integer(), nullable=True),
    sa.Column('units_sold', sa.Integer(), nullable=True),
    sa.Column('revenue', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('refund_amount', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('conversion_rate', sa.Numeric(precision=6, scale=4), nullable=True),
    sa.Column('currency', sa.String(length=3), server_default='CNY', nullable=False),
    sa.Column('coverage_note', sqlmodel.sql.sqltypes.AutoString(length=255), nullable=True),
    sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name='ck_pdm_currency_format'),
    sa.CheckConstraint('conversion_rate IS NULL OR (visits IS NOT NULL AND visits > 0)', name='ck_pdm_conversion_requires_visits'),
    sa.CheckConstraint('orders IS NULL OR orders >= 0', name='ck_pdm_orders_non_negative'),
    sa.CheckConstraint('units_sold IS NULL OR units_sold >= 0', name='ck_pdm_units_sold_non_negative'),
    sa.CheckConstraint('visits IS NULL OR visits >= 0', name='ck_pdm_visits_non_negative'),
    sa.ForeignKeyConstraint(['owner_id'], ['user.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['product_id'], ['products.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('owner_id', 'product_id', 'metric_date', name='uq_product_daily_metrics_owner_product_date')
    )
    op.create_index('ix_pdm_owner_metric_date', 'product_daily_metrics', ['owner_id', 'metric_date'], unique=False)
    op.create_index(op.f('ix_product_daily_metrics_owner_id'), 'product_daily_metrics', ['owner_id'], unique=False)
    op.create_table('promotion_products',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('owner_id', sa.Uuid(), nullable=False),
    sa.Column('promotion_id', sa.Uuid(), nullable=False),
    sa.Column('product_id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['owner_id'], ['user.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['product_id'], ['products.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['promotion_id'], ['promotions.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('promotion_id', 'product_id', name='uq_promotion_products_promotion_product')
    )
    op.create_index(op.f('ix_promotion_products_owner_id'), 'promotion_products', ['owner_id'], unique=False)
    op.create_table('competitor_product_links',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('owner_id', sa.Uuid(), nullable=False),
    sa.Column('competitor_product_id', sa.Uuid(), nullable=False),
    sa.Column('product_id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['competitor_product_id'], ['competitor_products.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['owner_id'], ['user.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['product_id'], ['products.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('competitor_product_id', 'product_id', name='uq_competitor_product_links_pair')
    )
    op.create_index(op.f('ix_competitor_product_links_owner_id'), 'competitor_product_links', ['owner_id'], unique=False)
    op.create_table('competitor_snapshots',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('owner_id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.Column('is_demo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('source_type', sa.Enum('manual', 'import', 'provider', 'demo', name='ck_source_type', native_enum=False, create_constraint=True, length=16), nullable=False),
    sa.Column('source_ref', sqlmodel.sql.sqltypes.AutoString(length=512), nullable=True),
    sa.Column('competitor_product_id', sa.Uuid(), nullable=False),
    sa.Column('collection_run_id', sa.Uuid(), nullable=True),
    sa.Column('price', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('list_price', sa.Numeric(precision=12, scale=2), nullable=True),
    sa.Column('currency', sa.String(length=3), server_default='CNY', nullable=False),
    sa.Column('rating', sa.Numeric(precision=3, scale=2), nullable=True),
    sa.Column('review_count', sa.Integer(), nullable=True),
    sa.Column('status', sa.Enum('ok', 'missing', 'error', 'unsupported', name='ck_competitor_snapshots_status', native_enum=False, create_constraint=True), nullable=False),
    sa.Column('observed_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.Column('collected_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.CheckConstraint("currency ~ '^[A-Z]{3}$'", name='ck_competitor_snapshots_currency_format'),
    sa.CheckConstraint('list_price IS NULL OR list_price >= 0', name='ck_competitor_snapshots_list_price_non_negative'),
    sa.CheckConstraint('price IS NULL OR price >= 0', name='ck_competitor_snapshots_price_non_negative'),
    sa.CheckConstraint('rating IS NULL OR (rating >= 0 AND rating <= 5)', name='ck_competitor_snapshots_rating_range'),
    sa.CheckConstraint('review_count IS NULL OR review_count >= 0', name='ck_competitor_snapshots_review_count_non_negative'),
    sa.ForeignKeyConstraint(['collection_run_id'], ['collection_runs.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['competitor_product_id'], ['competitor_products.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['owner_id'], ['user.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_competitor_snapshots_owner_id'), 'competitor_snapshots', ['owner_id'], unique=False)
    op.create_index('ix_competitor_snapshots_product_observed', 'competitor_snapshots', ['competitor_product_id', 'observed_at'], unique=False)
    op.create_index('uq_competitor_snapshots_idempotency', 'competitor_snapshots', ['owner_id', 'competitor_product_id', 'observed_at', 'source_type', sa.literal_column("COALESCE(source_ref, '')")], unique=True)
    # ### end Alembic commands ###


def downgrade():
    # ### commands auto generated by Alembic - please adjust! ###
    op.drop_index('uq_competitor_snapshots_idempotency', table_name='competitor_snapshots')
    op.drop_index('ix_competitor_snapshots_product_observed', table_name='competitor_snapshots')
    op.drop_index(op.f('ix_competitor_snapshots_owner_id'), table_name='competitor_snapshots')
    op.drop_table('competitor_snapshots')
    op.drop_index(op.f('ix_competitor_product_links_owner_id'), table_name='competitor_product_links')
    op.drop_table('competitor_product_links')
    op.drop_index(op.f('ix_promotion_products_owner_id'), table_name='promotion_products')
    op.drop_table('promotion_products')
    op.drop_index(op.f('ix_product_daily_metrics_owner_id'), table_name='product_daily_metrics')
    op.drop_index('ix_pdm_owner_metric_date', table_name='product_daily_metrics')
    op.drop_table('product_daily_metrics')
    op.drop_index('ix_product_costs_product_effective', table_name='product_costs')
    op.drop_index(op.f('ix_product_costs_owner_id'), table_name='product_costs')
    op.drop_table('product_costs')
    op.drop_index('ix_order_items_product', table_name='order_items')
    op.drop_index(op.f('ix_order_items_owner_id'), table_name='order_items')
    op.drop_table('order_items')
    op.drop_index(op.f('ix_inventory_snapshots_owner_id'), table_name='inventory_snapshots')
    op.drop_index('ix_inventory_product_observed', table_name='inventory_snapshots')
    op.drop_table('inventory_snapshots')
    op.drop_index(op.f('ix_competitor_products_owner_id'), table_name='competitor_products')
    op.drop_index('ix_competitor_products_competitor', table_name='competitor_products')
    op.drop_table('competitor_products')
    op.drop_index('ix_promotions_owner_window', table_name='promotions')
    op.drop_index(op.f('ix_promotions_owner_id'), table_name='promotions')
    op.drop_table('promotions')
    op.drop_index('ix_products_owner_status', table_name='products')
    op.drop_index(op.f('ix_products_owner_id'), table_name='products')
    op.drop_table('products')
    op.drop_index('ix_orders_owner_status', table_name='orders')
    op.drop_index('ix_orders_owner_ordered_at', table_name='orders')
    op.drop_index(op.f('ix_orders_owner_id'), table_name='orders')
    op.drop_table('orders')
    op.drop_index(op.f('ix_competitors_owner_id'), table_name='competitors')
    op.drop_table('competitors')
    op.drop_index('ix_collection_runs_owner_started', table_name='collection_runs')
    op.drop_index(op.f('ix_collection_runs_owner_id'), table_name='collection_runs')
    op.drop_table('collection_runs')
    # ### end Alembic commands ###
