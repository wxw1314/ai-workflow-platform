"""analysis_masking_tables

Revision ID: a9c1d2e3f4b5
Revises: 655acfd1f343
Create Date: 2026-12-17 10:00:00.000000

"""
import sqlalchemy as sa
import sqlmodel.sql.sqltypes
from alembic import op

revision = 'a9c1d2e3f4b5'
down_revision = '655acfd1f343'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'analysis_sku_aliases',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('owner_id', sa.Uuid(), nullable=False),
        sa.Column('alias', sqlmodel.sql.sqltypes.AutoString(length=40), nullable=False),
        sa.Column('sku_ciphertext', sa.LargeBinary(), nullable=False),
        sa.Column('sku_hmac', sqlmodel.sql.sqltypes.AutoString(length=64), nullable=False),
        sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(['owner_id'], ['user.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('owner_id', 'alias', name='uq_analysis_sku_aliases_owner_alias'),
        sa.UniqueConstraint('owner_id', 'sku_hmac', name='uq_analysis_sku_aliases_owner_hmac'),
    )
    op.create_table(
        'analysis_turn_reveals',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('owner_id', sa.Uuid(), nullable=False),
        sa.Column('thread_id', sqlmodel.sql.sqltypes.AutoString(length=128), nullable=False),
        sa.Column('turn_seq', sa.Integer(), nullable=False),
        sa.Column('payload_ciphertext', sa.LargeBinary(), nullable=False),
        sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(['owner_id'], ['user.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('thread_id', 'turn_seq', name='uq_analysis_turn_reveals_thread_turn'),
    )


def downgrade():
    op.drop_table('analysis_turn_reveals')
    op.drop_table('analysis_sku_aliases')
