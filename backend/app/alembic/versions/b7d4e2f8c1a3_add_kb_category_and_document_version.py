"""Add knowledge base category and document version fields (EC-034)

知识库分类与文档版本/有效期：
- knowledgebase.category：固定分类，存量数据归入 other，非破坏性。
- document.version / effective_until：可为空，存量文档视为未标注版本、长期有效。

Revision ID: b7d4e2f8c1a3
Revises: f3b8c1d5a7e2
Create Date: 2026-12-07 10:00:00.000000

"""
import sqlalchemy as sa
import sqlmodel.sql.sqltypes
from alembic import op

# revision identifiers, used by Alembic.
revision = 'b7d4e2f8c1a3'
down_revision = 'f3b8c1d5a7e2'
branch_labels = None
depends_on = None


# 与 app/models.py 的 KnowledgeBaseCategory 保持一致；
# 使用 VARCHAR + CHECK，不使用 PostgreSQL enum 类型。
CATEGORY_VALUES = (
    'product_info',
    'pricing_strategy',
    'business_rules',
    'historical_reports',
    'other',
)


def upgrade():
    # 1. 知识库分类：给存量知识库一个兜底分类，再收紧为 NOT NULL
    op.add_column(
        'knowledgebase',
        sa.Column(
            'category',
            sqlmodel.sql.sqltypes.AutoString(length=32),
            nullable=False,
            server_default='other',
        ),
    )
    op.create_check_constraint(
        'ck_knowledgebase_category',
        'knowledgebase',
        "category IN ("
        + ", ".join(f"'{value}'" for value in CATEGORY_VALUES)
        + ")",
    )

    # 2. 文档版本与有效期：允许为空，由上传方按需填写
    op.add_column(
        'document',
        sa.Column(
            'version',
            sqlmodel.sql.sqltypes.AutoString(length=64),
            nullable=True,
        ),
    )
    op.add_column(
        'document',
        sa.Column(
            'effective_until',
            sqlmodel.sql.sqltypes.UTCDateTime(),
            nullable=True,
        ),
    )


def downgrade():
    # 回滚顺序与 upgrade 相反；不删除任何业务数据行
    op.drop_column('document', 'effective_until')
    op.drop_column('document', 'version')

    op.drop_constraint(
        'ck_knowledgebase_category',
        'knowledgebase',
        type_='check',
    )
    op.drop_column('knowledgebase', 'category')
