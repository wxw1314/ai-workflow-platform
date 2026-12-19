"""competitor status, link traceability and owner consistency

Revision ID: c5d8e2f1a9b3
Revises: a7c3d9e1f2b4
Create Date: 2026-12-04 00:00:00.000000

"""
import sqlalchemy as sa
import sqlmodel.sql.sqltypes
from alembic import op

# revision identifiers, used by Alembic.
revision = 'c5d8e2f1a9b3'
down_revision = 'a7c3d9e1f2b4'
branch_labels = None
depends_on = None

STATUS3 = "status IN ('active', 'inactive', 'archived')"
STATUS2 = "status IN ('active', 'inactive')"


def upgrade():
    # 1. 状态列：先带 server_default 回填，再移除默认值以与模型一致
    op.add_column('competitors', sa.Column('status', sa.String(length=8), nullable=False, server_default='active'))
    op.add_column('competitor_products', sa.Column('status', sa.String(length=8), nullable=False, server_default='active'))
    op.add_column('competitor_product_links', sa.Column('status', sa.String(length=8), nullable=False, server_default='active'))
    op.add_column('competitor_product_links', sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False, server_default=sa.text('now()')))
    op.add_column('competitor_product_links', sa.Column('updated_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False, server_default=sa.text('now()')))
    for table in ('competitors', 'competitor_products', 'competitor_product_links'):
        op.alter_column(table, 'status', server_default=None)
    op.alter_column('competitor_product_links', 'created_at', server_default=None)
    op.alter_column('competitor_product_links', 'updated_at', server_default=None)
    op.create_check_constraint('ck_competitors_status', 'competitors', STATUS3)
    op.create_check_constraint('ck_competitor_products_status', 'competitor_products', STATUS3)
    op.create_check_constraint('ck_competitor_product_links_status', 'competitor_product_links', STATUS2)

    # 2. 同 owner 下竞品名称唯一；父表 (id, owner_id) 唯一键供复合外键引用
    op.create_unique_constraint('uq_competitors_owner_platform_name', 'competitors', ['owner_id', 'platform', 'name'])
    op.create_unique_constraint('uq_competitors_id_owner', 'competitors', ['id', 'owner_id'])
    op.create_unique_constraint('uq_competitor_products_id_owner', 'competitor_products', ['id', 'owner_id'])

    # 3. 单列外键替换为 (xxx_id, owner_id) 复合外键，数据库层保证 owner 一致
    op.drop_constraint('competitor_products_competitor_id_fkey', 'competitor_products', type_='foreignkey')
    op.create_foreign_key(
        'fk_competitor_products_competitor_owner', 'competitor_products', 'competitors',
        ['competitor_id', 'owner_id'], ['id', 'owner_id'], ondelete='CASCADE',
    )
    op.drop_constraint('competitor_product_links_competitor_product_id_fkey', 'competitor_product_links', type_='foreignkey')
    op.drop_constraint('competitor_product_links_product_id_fkey', 'competitor_product_links', type_='foreignkey')
    op.create_foreign_key(
        'fk_competitor_product_links_cp_owner', 'competitor_product_links', 'competitor_products',
        ['competitor_product_id', 'owner_id'], ['id', 'owner_id'], ondelete='CASCADE',
    )
    op.create_foreign_key(
        'fk_competitor_product_links_product_owner', 'competitor_product_links', 'products',
        ['product_id', 'owner_id'], ['id', 'owner_id'], ondelete='CASCADE',
    )

    # 4. 按自有商品反查关联的索引
    op.create_index('ix_competitor_product_links_product_id', 'competitor_product_links', ['product_id'], unique=False)


def downgrade():
    op.drop_index('ix_competitor_product_links_product_id', table_name='competitor_product_links')

    op.drop_constraint('fk_competitor_product_links_product_owner', 'competitor_product_links', type_='foreignkey')
    op.drop_constraint('fk_competitor_product_links_cp_owner', 'competitor_product_links', type_='foreignkey')
    op.create_foreign_key(
        'competitor_product_links_product_id_fkey', 'competitor_product_links', 'products',
        ['product_id'], ['id'], ondelete='CASCADE',
    )
    op.create_foreign_key(
        'competitor_product_links_competitor_product_id_fkey', 'competitor_product_links', 'competitor_products',
        ['competitor_product_id'], ['id'], ondelete='CASCADE',
    )
    op.drop_constraint('fk_competitor_products_competitor_owner', 'competitor_products', type_='foreignkey')
    op.create_foreign_key(
        'competitor_products_competitor_id_fkey', 'competitor_products', 'competitors',
        ['competitor_id'], ['id'], ondelete='CASCADE',
    )

    op.drop_constraint('uq_competitor_products_id_owner', 'competitor_products', type_='unique')
    op.drop_constraint('uq_competitors_id_owner', 'competitors', type_='unique')
    op.drop_constraint('uq_competitors_owner_platform_name', 'competitors', type_='unique')

    op.drop_constraint('ck_competitor_product_links_status', 'competitor_product_links', type_='check')
    op.drop_constraint('ck_competitor_products_status', 'competitor_products', type_='check')
    op.drop_constraint('ck_competitors_status', 'competitors', type_='check')
    op.drop_column('competitor_product_links', 'updated_at')
    op.drop_column('competitor_product_links', 'created_at')
    op.drop_column('competitor_product_links', 'status')
    op.drop_column('competitor_products', 'status')
    op.drop_column('competitors', 'status')
