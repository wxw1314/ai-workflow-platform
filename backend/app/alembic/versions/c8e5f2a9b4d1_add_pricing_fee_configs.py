"""add pricing_fee_configs

Revision ID: c8e5f2a9b4d1
Revises: b7d4e2f8c1a3
Create Date: 2026-12-08

EC-040：新增 pricing_fee_configs 表，费用落库供定价情景计算叠加。
纯加表迁移；downgrade 直接删表，无数据风险。
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'c8e5f2a9b4d1'
down_revision = 'a1c7e3f9d5b2'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'pricing_fee_configs',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('owner_id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('is_demo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column(
            'source_type', sa.String(length=16), nullable=False,
            server_default='manual',
        ),
        sa.Column('source_ref', sa.String(length=512), nullable=True),
        sa.Column('collected_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('product_id', sa.Uuid(), nullable=True),
        sa.Column('platform', sa.String(length=16), nullable=True),
        sa.Column('fee_type', sa.String(length=32), nullable=False),
        sa.Column('rate', sa.Numeric(precision=6, scale=6), nullable=True),
        sa.Column('fixed_amount', sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column('fee_currency', sa.String(length=3), nullable=True),
        sa.Column('label', sa.String(length=128), nullable=True),
        sa.Column('source_note', sa.String(length=500), nullable=False),
        sa.Column('effective_from', sa.DateTime(timezone=True), nullable=False),
        sa.Column('effective_to', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ['owner_id'], ['user.id'], ondelete='CASCADE',
            name='fk_pricing_fee_configs_owner',
        ),
        sa.ForeignKeyConstraint(
            ['product_id'], ['products.id'], ondelete='CASCADE',
            name='fk_pricing_fee_configs_product',
        ),
        sa.CheckConstraint(
            "rate IS NOT NULL OR fixed_amount IS NOT NULL",
            name='ck_pricing_fee_configs_amount_present',
        ),
        sa.CheckConstraint(
            "(fixed_amount IS NULL) OR (fixed_amount IS NOT NULL AND fee_currency IS NOT NULL)",
            name='ck_pricing_fee_configs_fixed_requires_currency',
        ),
        sa.CheckConstraint(
            "rate IS NULL OR (rate >= 0 AND rate <= 1)",
            name='ck_pricing_fee_configs_rate_range',
        ),
        sa.CheckConstraint(
            "fixed_amount IS NULL OR fixed_amount >= 0",
            name='ck_pricing_fee_configs_fixed_non_negative',
        ),
        sa.CheckConstraint(
            "effective_to IS NULL OR effective_to > effective_from",
            name='ck_pricing_fee_configs_effective_range',
        ),
        sa.CheckConstraint(
            "fee_currency IS NULL OR fee_currency ~ '^[A-Z]{3}$'",
            name='ck_pricing_fee_configs_currency_format',
        ),
        sa.CheckConstraint(
            "fee_type IN ('platform_commission', 'tax', 'shipping', 'other')",
            name='ck_pricing_fee_configs_fee_type',
        ),
        sa.CheckConstraint(
            "product_id IS NOT NULL OR platform IS NOT NULL",
            name='ck_pricing_fee_configs_scope_present',
        ),
        sa.CheckConstraint(
            "platform IS NULL OR platform IN ('taobao', 'tmall', 'jd', 'pdd', "
            "'douyin', 'xiaohongshu', 'shopify', 'other')",
            name='ck_pricing_fee_configs_platform',
        ),
        # owner 与所引用商品必须属于同一租户（对标 fk_competitor_snapshots_cp_owner）
        sa.ForeignKeyConstraint(
            ['product_id', 'owner_id'],
            ['products.id', 'products.owner_id'],
            ondelete='CASCADE',
            name='fk_pricing_fee_configs_product_owner',
        ),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'ix_pricing_fee_configs_owner_effective',
        'pricing_fee_configs',
        ['owner_id', 'effective_from'],
    )
    op.create_index(
        'ix_pricing_fee_configs_owner_product',
        'pricing_fee_configs',
        ['owner_id', 'product_id'],
    )
    # 去重索引：NULLS NOT DISTINCT 保证 platform 级费用（product_id 为 NULL）
    # 的重复提交也会被拒绝，普通唯一索引会把多个 NULL 视为互不相同。
    op.create_index(
        'uq_pricing_fee_configs_dedup',
        'pricing_fee_configs',
        ['owner_id', 'product_id', 'platform', 'fee_type', 'label', 'effective_from'],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )


def downgrade() -> None:
    op.drop_index('ix_pricing_fee_configs_owner_product', table_name='pricing_fee_configs')
    op.drop_index('ix_pricing_fee_configs_owner_effective', table_name='pricing_fee_configs')
    op.drop_table('pricing_fee_configs')
