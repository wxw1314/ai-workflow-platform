"""add action_executions

Revision ID: e2a5d8b1c3f7
Revises: d1f4c7a9e2b6
Create Date: 2026-12-09

EC-042：新增 action_executions（受控执行记录）。审批与执行分开持久化，
(owner_id, idempotency_key) 唯一保证同一幂等键不会执行两次；
status=unknown 表示第三方结果不确定，必须先查询再处理。

纯加表迁移；downgrade 直接删表，不影响既有审批数据。
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = 'e2a5d8b1c3f7'
down_revision = 'd1f4c7a9e2b6'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'action_executions',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('owner_id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('request_id', sa.Uuid(), nullable=False),
        sa.Column('idempotency_key', sa.String(length=128), nullable=False),
        sa.Column('adapter_key', sa.String(length=32), nullable=False),
        sa.Column(
            'status', sa.String(length=9), nullable=False, server_default='running'
        ),
        sa.Column('attempt', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('external_ref', sa.String(length=128), nullable=True),
        sa.Column(
            'request_summary', postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.Column(
            'response_summary', postgresql.JSONB(astext_type=sa.Text()), nullable=True
        ),
        sa.Column('error_code', sa.String(length=64), nullable=True),
        sa.Column('error_message', sa.String(length=500), nullable=True),
        sa.Column('started_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ['owner_id'], ['user.id'], ondelete='CASCADE',
            name='fk_action_executions_owner',
        ),
        sa.ForeignKeyConstraint(
            ['request_id', 'owner_id'],
            ['approval_requests.id', 'approval_requests.owner_id'],
            ondelete='CASCADE',
            name='fk_action_executions_request_owner',
        ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint(
            'owner_id', 'idempotency_key',
            name='uq_action_executions_owner_idempotency',
        ),
        sa.CheckConstraint(
            "status IN ('running', 'succeeded', 'failed', 'unknown')",
            name='ck_action_executions_status',
        ),
        sa.CheckConstraint(
            'attempt >= 1', name='ck_action_executions_attempt_positive'
        ),
        sa.CheckConstraint(
            'finished_at IS NULL OR finished_at >= started_at',
            name='ck_action_executions_finish_after_start',
        ),
        sa.CheckConstraint(
            "status = 'running' OR finished_at IS NOT NULL",
            name='ck_action_executions_finished_when_settled',
        ),
    )
    op.create_index('ix_action_executions_owner_id', 'action_executions', ['owner_id'])
    op.create_index(
        'ix_action_executions_request_id', 'action_executions', ['request_id']
    )
    op.create_index(
        'ix_action_executions_request_created',
        'action_executions',
        ['request_id', 'created_at'],
    )
    op.create_index(
        'ix_action_executions_owner_status',
        'action_executions',
        ['owner_id', 'status'],
    )


def downgrade() -> None:
    op.drop_index(
        'ix_action_executions_owner_status', table_name='action_executions'
    )
    op.drop_index(
        'ix_action_executions_request_created', table_name='action_executions'
    )
    op.drop_index(
        'ix_action_executions_request_id', table_name='action_executions'
    )
    op.drop_index('ix_action_executions_owner_id', table_name='action_executions')
    op.drop_table('action_executions')
