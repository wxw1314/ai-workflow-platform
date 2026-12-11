"""promotion_products owner consistency and product_id index

Revision ID: a7c3d9e1f2b4
Revises: e87e0cb945d5
Create Date: 2026-12-03 00:00:00.000000

"""
from alembic import op

# revision identifiers, used by Alembic.
revision = 'a7c3d9e1f2b4'
down_revision = 'e87e0cb945d5'
branch_labels = None
depends_on = None


def upgrade():
    # 复合外键必须引用唯一键：先给父表加 (id, owner_id) 唯一约束
    op.create_unique_constraint('uq_products_id_owner', 'products', ['id', 'owner_id'])
    op.create_unique_constraint('uq_promotions_id_owner', 'promotions', ['id', 'owner_id'])
    # 用复合外键替换单列外键，数据库层保证关联行与促销、商品同 owner
    op.drop_constraint('promotion_products_promotion_id_fkey', 'promotion_products', type_='foreignkey')
    op.drop_constraint('promotion_products_product_id_fkey', 'promotion_products', type_='foreignkey')
    op.create_foreign_key(
        'fk_promotion_products_promotion_owner', 'promotion_products', 'promotions',
        ['promotion_id', 'owner_id'], ['id', 'owner_id'], ondelete='CASCADE',
    )
    op.create_foreign_key(
        'fk_promotion_products_product_owner', 'promotion_products', 'products',
        ['product_id', 'owner_id'], ['id', 'owner_id'], ondelete='CASCADE',
    )
    op.create_index('ix_promotion_products_product_id', 'promotion_products', ['product_id'], unique=False)


def downgrade():
    op.drop_index('ix_promotion_products_product_id', table_name='promotion_products')
    op.drop_constraint('fk_promotion_products_product_owner', 'promotion_products', type_='foreignkey')
    op.drop_constraint('fk_promotion_products_promotion_owner', 'promotion_products', type_='foreignkey')
    op.create_foreign_key(
        'promotion_products_product_id_fkey', 'promotion_products', 'products',
        ['product_id'], ['id'], ondelete='CASCADE',
    )
    op.create_foreign_key(
        'promotion_products_promotion_id_fkey', 'promotion_products', 'promotions',
        ['promotion_id'], ['id'], ondelete='CASCADE',
    )
    op.drop_constraint('uq_promotions_id_owner', 'promotions', type_='unique')
    op.drop_constraint('uq_products_id_owner', 'products', type_='unique')
