"""EC-035 新增经营分析会话表

经营分析 Agent 不绑定知识库，无法复用 conversation 表（knowledge_base_id
为 NOT NULL 外键），因此新建 analysis_conversation 表。
downgrade 只删表，不涉及业务数据回填。

Revision ID: a1c7e3f9d5b2
Revises: b7d4e2f8c1a3
Create Date: 2026-12-07
"""

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "a1c7e3f9d5b2"
down_revision = "b7d4e2f8c1a3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "analysis_conversation",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["user.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_analysis_conversation_owner_id"),
        "analysis_conversation",
        ["owner_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_analysis_conversation_owner_id"),
        table_name="analysis_conversation",
    )
    op.drop_table("analysis_conversation")
