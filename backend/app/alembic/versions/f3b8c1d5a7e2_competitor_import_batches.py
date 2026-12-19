"""EC-023 competitor_import_batches: CSV import batch records

Revision ID: f3b8c1d5a7e2
Revises: d9a4b7c3e1f6
Create Date: 2026-12-04

"""
import sqlalchemy as sa
import sqlmodel.sql.sqltypes
from alembic import op

revision = 'f3b8c1d5a7e2'
down_revision = 'd9a4b7c3e1f6'
branch_labels = None
depends_on = None


def upgrade():
    # 新表，无存量数据需要回填；只存元数据与计数，不存文件内容与逐行明细
    op.create_table(
        'competitor_import_batches',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('owner_id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.Column('is_demo', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('source_type', sa.Enum('manual', 'import', 'provider', 'demo', name='ck_source_type', native_enum=False, create_constraint=True, length=16), nullable=False),
        sa.Column('source_ref', sqlmodel.sql.sqltypes.AutoString(length=512), nullable=True),
        sa.Column('collected_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
        sa.Column('competitor_id', sa.Uuid(), nullable=False),
        sa.Column('filename', sqlmodel.sql.sqltypes.AutoString(length=255), nullable=False),
        sa.Column('file_sha256', sqlmodel.sql.sqltypes.AutoString(length=64), nullable=False),
        sa.Column('status', sqlmodel.sql.sqltypes.AutoString(length=16), nullable=False),
        sa.Column('total_rows', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.Column('inserted', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.Column('skipped', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.Column('rejected', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.CheckConstraint("status IN ('succeeded', 'partial', 'failed')", name='ck_competitor_import_batches_status'),
        sa.CheckConstraint('total_rows >= 0 AND inserted >= 0 AND skipped >= 0 AND rejected >= 0', name='ck_competitor_import_batches_counts_non_negative'),
        sa.CheckConstraint('inserted + skipped + rejected <= total_rows', name='ck_competitor_import_batches_counts_within_total'),
        sa.ForeignKeyConstraint(['competitor_id', 'owner_id'], ['competitors.id', 'competitors.owner_id'], name='fk_competitor_import_batches_competitor_owner', ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['owner_id'], ['user.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_competitor_import_batches_owner_id'), 'competitor_import_batches', ['owner_id'], unique=False)
    op.create_index('ix_competitor_import_batches_owner_created', 'competitor_import_batches', ['owner_id', 'created_at'], unique=False)


def downgrade():
    op.drop_index('ix_competitor_import_batches_owner_created', table_name='competitor_import_batches')
    op.drop_index(op.f('ix_competitor_import_batches_owner_id'), table_name='competitor_import_batches')
    op.drop_table('competitor_import_batches')
