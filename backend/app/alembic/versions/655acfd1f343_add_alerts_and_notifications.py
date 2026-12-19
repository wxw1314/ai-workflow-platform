"""add_alerts_and_notifications

Revision ID: 655acfd1f343
Revises: 5e6f14bdc05d
Create Date: 2026-12-10 10:00:00.000000

"""
import sqlalchemy as sa
import sqlmodel.sql.sqltypes
from alembic import op

revision = '655acfd1f343'
down_revision = '5e6f14bdc05d'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'alerts',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('owner_id', sa.Uuid(), nullable=False),
        sa.Column('task_id', sa.Uuid(), nullable=False),
        sa.Column('rule_key', sqlmodel.sql.sqltypes.AutoString(length=64), nullable=False),
        sa.Column('severity', sa.Enum('info', 'warning', 'critical', name='ck_alerts_severity', native_enum=False, create_constraint=True), nullable=False),
        sa.Column('status', sa.Enum('open', 'acknowledged', 'resolved', name='ck_alerts_status', native_enum=False, create_constraint=True), nullable=False, server_default='open'),
        sa.Column('evidence', sa.JSON(), nullable=True),
        sa.Column('occurrence_count', sa.Integer(), nullable=False, server_default=sa.text('1')),
        sa.Column('last_seen_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.Column('acknowledged_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
        sa.Column('resolved_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
        sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.CheckConstraint("rule_key <> ''", name='ck_alerts_rule_key_nonempty'),
        sa.CheckConstraint('occurrence_count >= 1', name='ck_alerts_occurrence_count_positive'),
        sa.ForeignKeyConstraint(['owner_id'], ['user.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['task_id'], ['monitoring_tasks.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_alerts_owner_id'), 'alerts', ['owner_id'], unique=False)
    op.create_index(op.f('ix_alerts_task_id'), 'alerts', ['task_id'], unique=False)
    op.create_index('ix_alerts_owner_status', 'alerts', ['owner_id', 'status'], unique=False)
    op.create_index('ix_alerts_owner_created', 'alerts', ['owner_id', 'created_at'], unique=False)
    op.create_index('ix_alerts_task_rule', 'alerts', ['task_id', 'rule_key'], unique=False)

    op.create_table(
        'notification_recipients',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('owner_id', sa.Uuid(), nullable=False),
        sa.Column('channel', sa.Enum('in_app', 'simulated', name='ck_notification_recipients_channel', native_enum=False, create_constraint=True), nullable=False),
        sa.Column('address', sqlmodel.sql.sqltypes.AutoString(length=320), nullable=False),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default=sa.text('true')),
        sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(['owner_id'], ['user.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('owner_id', 'channel', 'address', name='uq_notification_recipients_owner_channel_address'),
    )
    op.create_index(op.f('ix_notification_recipients_owner_id'), 'notification_recipients', ['owner_id'], unique=False)

    op.create_table(
        'notification_logs',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('owner_id', sa.Uuid(), nullable=False),
        sa.Column('alert_id', sa.Uuid(), nullable=False),
        sa.Column('recipient_id', sa.Uuid(), nullable=False),
        sa.Column('channel', sa.Enum('in_app', 'simulated', name='ck_notification_logs_channel', native_enum=False, create_constraint=True), nullable=False),
        sa.Column('template_key', sqlmodel.sql.sqltypes.AutoString(length=64), nullable=False),
        sa.Column('rendered_subject', sqlmodel.sql.sqltypes.AutoString(length=200), nullable=True),
        sa.Column('status', sa.Enum('pending', 'sent', 'failed', 'skipped', name='ck_notification_logs_status', native_enum=False, create_constraint=True), nullable=False, server_default='pending'),
        sa.Column('error_message', sqlmodel.sql.sqltypes.AutoString(length=500), nullable=True),
        sa.Column('sent_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
        sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(['alert_id'], ['alerts.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['owner_id'], ['user.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['recipient_id'], ['notification_recipients.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_notification_logs_owner_id'), 'notification_logs', ['owner_id'], unique=False)
    op.create_index(op.f('ix_notification_logs_alert_id'), 'notification_logs', ['alert_id'], unique=False)
    op.create_index(op.f('ix_notification_logs_recipient_id'), 'notification_logs', ['recipient_id'], unique=False)
    op.create_index('ix_notification_logs_alert_created', 'notification_logs', ['alert_id', 'created_at'], unique=False)
    op.create_index('ix_notification_logs_recipient_created', 'notification_logs', ['recipient_id', 'created_at'], unique=False)
    op.create_index('ix_notification_logs_owner_created', 'notification_logs', ['owner_id', 'created_at'], unique=False)


def downgrade():
    op.drop_index('ix_notification_logs_owner_created', table_name='notification_logs')
    op.drop_index('ix_notification_logs_recipient_created', table_name='notification_logs')
    op.drop_index('ix_notification_logs_alert_created', table_name='notification_logs')
    op.drop_index(op.f('ix_notification_logs_recipient_id'), table_name='notification_logs')
    op.drop_index(op.f('ix_notification_logs_alert_id'), table_name='notification_logs')
    op.drop_index(op.f('ix_notification_logs_owner_id'), table_name='notification_logs')
    op.drop_table('notification_logs')
    op.drop_index(op.f('ix_notification_recipients_owner_id'), table_name='notification_recipients')
    op.drop_table('notification_recipients')
    op.drop_index('ix_alerts_task_rule', table_name='alerts')
    op.drop_index('ix_alerts_owner_created', table_name='alerts')
    op.drop_index('ix_alerts_owner_status', table_name='alerts')
    op.drop_index(op.f('ix_alerts_task_id'), table_name='alerts')
    op.drop_index(op.f('ix_alerts_owner_id'), table_name='alerts')
    op.drop_table('alerts')
