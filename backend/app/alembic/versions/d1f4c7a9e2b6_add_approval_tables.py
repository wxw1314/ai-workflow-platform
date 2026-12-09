"""add approval tables and user.is_approver

Revision ID: d1f4c7a9e2b6
Revises: c8e5f2a9b4d1
Create Date: 2026-12-09

EC-041：新增 approval_requests（审批请求，乐观锁 version）与
approval_actions（只追加的审批动作审计，单调 seq 保证链顺序），
并为 user 增加审批人角色标记 is_approver。

downgrade 逆序删除：先删动作表（引用请求），再删请求表，最后删用户列。
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = 'd1f4c7a9e2b6'
down_revision = 'c8e5f2a9b4d1'
branch_labels = None
depends_on = None


STATUS_VALUES = "'pending', 'approved', 'rejected', 'expired', 'executing', 'succeeded', 'failed'"


def upgrade() -> None:
    op.add_column(
        'user',
        sa.Column(
            'is_approver',
            sa.Boolean(),
            nullable=False,
            server_default=sa.text('false'),
        ),
    )

    op.create_table(
        'approval_requests',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('owner_id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('requester_id', sa.Uuid(), nullable=False),
        sa.Column('approver_id', sa.Uuid(), nullable=True),
        sa.Column('action_type', sa.String(length=17), nullable=False),
        sa.Column('target_type', sa.String(length=9), nullable=False),
        sa.Column('target_id', sa.Uuid(), nullable=False),
        sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('payload_hash', sa.String(length=64), nullable=False),
        sa.Column('status', sa.String(length=9), nullable=False, server_default='pending'),
        sa.Column('reason', sa.String(length=500), nullable=True),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False, server_default='1'),
        sa.ForeignKeyConstraint(
            ['owner_id'], ['user.id'], ondelete='CASCADE',
            name='fk_approval_requests_owner',
        ),
        sa.ForeignKeyConstraint(
            ['requester_id'], ['user.id'], ondelete='CASCADE',
            name='fk_approval_requests_requester',
        ),
        sa.ForeignKeyConstraint(
            ['approver_id'], ['user.id'], ondelete='SET NULL',
            name='fk_approval_requests_approver',
        ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('id', 'owner_id', name='uq_approval_requests_id_owner'),
        sa.CheckConstraint(
            f"status IN ({STATUS_VALUES})",
            name='ck_approval_requests_status',
        ),
        sa.CheckConstraint(
            "action_type IN ('price_adjust', 'promotion_publish')",
            name='ck_approval_requests_action_type',
        ),
        sa.CheckConstraint(
            "target_type IN ('product', 'promotion')",
            name='ck_approval_requests_target_type',
        ),
        sa.CheckConstraint(
            "payload_hash ~ '^[0-9a-f]{64}$'",
            name='ck_approval_requests_payload_hash_format',
        ),
        sa.CheckConstraint(
            'version >= 1', name='ck_approval_requests_version_positive'
        ),
        sa.CheckConstraint(
            'expires_at > created_at',
            name='ck_approval_requests_expires_after_created',
        ),
        sa.CheckConstraint(
            'decided_at IS NULL OR decided_at >= created_at',
            name='ck_approval_requests_decided_after_created',
        ),
    )
    op.create_index(
        'ix_approval_requests_owner_id', 'approval_requests', ['owner_id']
    )
    op.create_index(
        'ix_approval_requests_requester_id', 'approval_requests', ['requester_id']
    )
    op.create_index(
        'ix_approval_requests_owner_status_created',
        'approval_requests',
        ['owner_id', 'status', 'created_at'],
    )
    op.create_index(
        'ix_approval_requests_requester_created',
        'approval_requests',
        ['requester_id', 'created_at'],
    )
    op.create_index(
        'ix_approval_requests_pending_expiry',
        'approval_requests',
        ['status', 'expires_at'],
    )

    op.create_table(
        'approval_actions',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('owner_id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            'seq',
            sa.BigInteger(),
            sa.Identity(always=True),
            nullable=False,
            unique=True,
        ),
        sa.Column('request_id', sa.Uuid(), nullable=False),
        sa.Column('actor_id', sa.Uuid(), nullable=True),
        sa.Column('kind', sa.String(length=15), nullable=False),
        sa.Column('from_status', sa.String(length=16), nullable=True),
        sa.Column('to_status', sa.String(length=9), nullable=False),
        sa.Column('reason', sa.String(length=500), nullable=True),
        sa.Column('payload_hash', sa.String(length=64), nullable=False),
        sa.Column(
            'self_approved', sa.Boolean(), nullable=False,
            server_default=sa.text('false'),
        ),
        sa.ForeignKeyConstraint(
            ['request_id', 'owner_id'],
            ['approval_requests.id', 'approval_requests.owner_id'],
            ondelete='CASCADE',
            name='fk_approval_actions_request_owner',
        ),
        sa.ForeignKeyConstraint(
            ['owner_id'], ['user.id'], ondelete='CASCADE',
            name='fk_approval_actions_owner',
        ),
        sa.ForeignKeyConstraint(
            ['actor_id'], ['user.id'], ondelete='SET NULL',
            name='fk_approval_actions_actor',
        ),
        sa.PrimaryKeyConstraint('id'),
        sa.CheckConstraint(
            "kind IN ('submit', 'approve', 'reject', 'expire', "
            "'begin_execution', 'succeed', 'fail')",
            name='ck_approval_actions_kind',
        ),
        sa.CheckConstraint(
            f"to_status IN ({STATUS_VALUES})",
            name='ck_approval_actions_to_status',
        ),
        sa.CheckConstraint(
            f"from_status IS NULL OR from_status IN ({STATUS_VALUES})",
            name='ck_approval_actions_from_status',
        ),
        sa.CheckConstraint(
            "kind <> 'reject' OR (reason IS NOT NULL AND length(btrim(reason)) > 0)",
            name='ck_approval_actions_reject_requires_reason',
        ),
    )
    op.create_index('ix_approval_actions_owner_id', 'approval_actions', ['owner_id'])
    op.create_index(
        'ix_approval_actions_request_id', 'approval_actions', ['request_id']
    )
    op.create_index(
        'ix_approval_actions_request_created',
        'approval_actions',
        ['request_id', 'created_at'],
    )
    op.create_index(
        'ix_approval_actions_owner_created',
        'approval_actions',
        ['owner_id', 'created_at'],
    )


def downgrade() -> None:
    op.drop_index('ix_approval_actions_owner_created', table_name='approval_actions')
    op.drop_index('ix_approval_actions_request_created', table_name='approval_actions')
    op.drop_index('ix_approval_actions_request_id', table_name='approval_actions')
    op.drop_index('ix_approval_actions_owner_id', table_name='approval_actions')
    op.drop_table('approval_actions')

    op.drop_index(
        'ix_approval_requests_pending_expiry', table_name='approval_requests'
    )
    op.drop_index(
        'ix_approval_requests_requester_created', table_name='approval_requests'
    )
    op.drop_index(
        'ix_approval_requests_owner_status_created', table_name='approval_requests'
    )
    op.drop_index('ix_approval_requests_requester_id', table_name='approval_requests')
    op.drop_index('ix_approval_requests_owner_id', table_name='approval_requests')
    op.drop_table('approval_requests')

    op.drop_column('user', 'is_approver')
