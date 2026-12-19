"""add_audit_logs

Revision ID: 43e0b5eb193b
Revises: e2a5d8b1c3f7
Create Date: 2026-12-09 17:53:44.196330

EC-043：新增 audit_logs 表，用于跨域通用操作审计历史。
"""
from alembic import op
import sqlalchemy as sa
import sqlmodel.sql.sqltypes
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = '43e0b5eb193b'
down_revision = 'e2a5d8b1c3f7'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'audit_logs',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('owner_id', sa.Uuid(), nullable=False),
        sa.Column('actor_id', sa.Uuid(), nullable=True),
        sa.Column('request_id', sqlmodel.sql.sqltypes.AutoString(length=128), nullable=True),
        sa.Column('action', sqlmodel.sql.sqltypes.AutoString(length=64), nullable=False),
        sa.Column('resource_type', sqlmodel.sql.sqltypes.AutoString(length=64), nullable=False),
        sa.Column('resource_id', sa.Uuid(), nullable=False),
        sa.Column('result', sqlmodel.sql.sqltypes.AutoString(length=16), nullable=False),
        sa.Column('error_category', sqlmodel.sql.sqltypes.AutoString(length=64), nullable=True),
        sa.Column('error_message', sqlmodel.sql.sqltypes.AutoString(length=500), nullable=True),
        sa.Column('summary', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.CheckConstraint("result IN ('success', 'failed', 'unknown')", name='ck_audit_logs_result'),
        sa.ForeignKeyConstraint(['actor_id'], ['user.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['owner_id'], ['user.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_audit_logs_actor_created', 'audit_logs', ['actor_id', 'created_at'], unique=False)
    op.create_index('ix_audit_logs_owner_created', 'audit_logs', ['owner_id', 'created_at'], unique=False)
    op.create_index(op.f('ix_audit_logs_owner_id'), 'audit_logs', ['owner_id'], unique=False)
    op.create_index('ix_audit_logs_request_id', 'audit_logs', ['request_id'], unique=False)
    op.create_index('ix_audit_logs_resource', 'audit_logs', ['resource_type', 'resource_id'], unique=False)


def downgrade():
    op.drop_index('ix_audit_logs_resource', table_name='audit_logs')
    op.drop_index('ix_audit_logs_request_id', table_name='audit_logs')
    op.drop_index(op.f('ix_audit_logs_owner_id'), table_name='audit_logs')
    op.drop_index('ix_audit_logs_owner_created', table_name='audit_logs')
    op.drop_index('ix_audit_logs_actor_created', table_name='audit_logs')
    op.drop_table('audit_logs')
