"""EC-021 competitor_snapshots: source_updated_at and owner-consistent FK

Revision ID: d9a4b7c3e1f6
Revises: c5d8e2f1a9b3
Create Date: 2026-12-04

"""
import sqlalchemy as sa
import sqlmodel.sql.sqltypes
from alembic import op

revision = 'd9a4b7c3e1f6'
down_revision = 'c5d8e2f1a9b3'
branch_labels = None
depends_on = None


def upgrade():
    # 可空新列，存量行无需回填；来源未提供更新时间时保持 NULL
    op.add_column(
        'competitor_snapshots',
        sa.Column('source_updated_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
    )
    # owner 一致性：(competitor_product_id, owner_id) 必须与竞品商品的 (id, owner_id) 一致
    op.create_foreign_key(
        'fk_competitor_snapshots_cp_owner',
        'competitor_snapshots',
        'competitor_products',
        ['competitor_product_id', 'owner_id'],
        ['id', 'owner_id'],
        ondelete='CASCADE',
    )


def downgrade():
    op.drop_constraint('fk_competitor_snapshots_cp_owner', 'competitor_snapshots', type_='foreignkey')
    op.drop_column('competitor_snapshots', 'source_updated_at')
