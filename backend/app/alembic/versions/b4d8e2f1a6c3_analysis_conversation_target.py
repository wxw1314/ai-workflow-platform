"""analysis_conversation_target

Revision ID: b4d8e2f1a6c3
Revises: a9c1d2e3f4b5
Create Date: 2026-12-18 10:00:00.000000

"""
import sqlalchemy as sa
import sqlmodel.sql.sqltypes
from alembic import op

revision = 'b4d8e2f1a6c3'
down_revision = 'a9c1d2e3f4b5'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        'analysis_conversation',
        sa.Column(
            'target_kind',
            sqlmodel.sql.sqltypes.AutoString(length=32),
            nullable=True,
        ),
    )
    op.add_column(
        'analysis_conversation',
        sa.Column('target_id', sa.Uuid(), nullable=True),
    )
    op.add_column(
        'analysis_conversation',
        sa.Column(
            'target_name',
            sqlmodel.sql.sqltypes.AutoString(length=255),
            nullable=True,
        ),
    )


def downgrade():
    op.drop_column('analysis_conversation', 'target_name')
    op.drop_column('analysis_conversation', 'target_id')
    op.drop_column('analysis_conversation', 'target_kind')
