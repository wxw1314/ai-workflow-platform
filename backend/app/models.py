import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal

import sqlalchemy as sa
from pydantic import EmailStr
from sqlalchemy import Column, Text
from sqlmodel import Field, Relationship, SQLModel


def get_datetime_utc() -> datetime:
    return datetime.now(UTC)


# Shared properties
class UserBase(SQLModel):
    email: EmailStr = Field(unique=True, index=True, max_length=255)
    is_active: bool = True
    is_superuser: bool = False
    # EC-041：审批人角色。owner_id 等于用户本人，同租户内没有第二个用户，
    # 因此「请求人 ≠ 审批人」只能靠平台级角色实现；仅超级管理员可通过
    # PATCH /users/{id} 授予，UserUpdateMe 不暴露该字段。
    is_approver: bool = False
    full_name: str | None = Field(default=None, max_length=255)


# Properties to receive via API on creation
class UserCreate(UserBase):
    password: str = Field(min_length=8, max_length=128)


class UserRegister(SQLModel):
    email: EmailStr = Field(max_length=255)
    password: str = Field(min_length=8, max_length=128)
    full_name: str | None = Field(default=None, max_length=255)


# Properties to receive via API on update, all are optional
class UserUpdate(SQLModel):
    email: EmailStr | None = Field(default=None, max_length=255)
    is_active: bool | None = None
    is_superuser: bool | None = None
    # EC-041：审批人角色只能由超级管理员通过 PATCH /users/{id} 授予
    is_approver: bool | None = None
    full_name: str | None = Field(default=None, max_length=255)
    password: str | None = Field(default=None, min_length=8, max_length=128)


class UserUpdateMe(SQLModel):
    full_name: str | None = Field(default=None, max_length=255)
    email: EmailStr | None = Field(default=None, max_length=255)


class UpdatePassword(SQLModel):
    current_password: str = Field(min_length=8, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


# Database model, database table inferred from class name
class User(UserBase, table=True):
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    hashed_password: str
    # 自增版本号：改密/重置后递增，使旧 JWT 立即失效
    token_version: int = Field(default=0, nullable=False)
    created_at: datetime | None = Field(default_factory=get_datetime_utc)
    items: list[Item] = Relationship(back_populates="owner", cascade_delete=True)
    knowledge_bases: list[KnowledgeBase] = Relationship(
      back_populates="owner",
      cascade_delete=True,
  )


# Properties to return via API, id is always required
class UserPublic(UserBase):
    id: uuid.UUID
    created_at: datetime | None = None


class UsersPublic(SQLModel):
    data: list[UserPublic]
    count: int


# Shared properties
class ItemBase(SQLModel):
    title: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=255)


# Properties to receive on item creation
class ItemCreate(ItemBase):
    pass


# Properties to receive on item update
class ItemUpdate(SQLModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=255)


# Database model, database table inferred from class name
class Item(ItemBase, table=True):
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    created_at: datetime | None = Field(default_factory=get_datetime_utc)
    owner_id: uuid.UUID = Field(
        foreign_key="user.id", nullable=False, ondelete="CASCADE"
    )
    owner: User | None = Relationship(back_populates="items")



# Properties to return via API, id is always required
class ItemPublic(ItemBase):
    id: uuid.UUID
    owner_id: uuid.UUID
    created_at: datetime | None = None


class ItemsPublic(SQLModel):
    data: list[ItemPublic]
    count: int


# Generic message
class Message(SQLModel):
    message: str


# JSON payload containing access token
class Token(SQLModel):
    access_token: str
    token_type: str = "bearer"


# Contents of JWT token
class TokenPayload(SQLModel):
    sub: str | None = None
    ver: int | None = None


class NewPassword(SQLModel):
    token: str
    new_password: str = Field(min_length=8, max_length=128)

class KnowledgeBaseCategory(StrEnum):
    """知识库分类（EC-034）。

    只允许规划的四类经营资料和兜底分类，避免出现无法预期归类的知识库；
    分类由 API 配置，Agent 检索时可按分类缩小范围。
    """

    product_info = "product_info"  # 产品资料
    pricing_strategy = "pricing_strategy"  # 定价策略
    business_rules = "business_rules"  # 经营规范
    historical_reports = "historical_reports"  # 历史报告
    other = "other"  # 其他


class KnowledgeBaseBase(SQLModel):
    name: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=1000)


class KnowledgeBaseCreate(KnowledgeBaseBase):
    # 新建知识库必须落在已知分类内；未指定时归入 other
    category: KnowledgeBaseCategory = Field(default=KnowledgeBaseCategory.other)


class KnowledgeBaseUpdate(SQLModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=1000)
    category: KnowledgeBaseCategory | None = Field(default=None)


class KnowledgeBase(KnowledgeBaseBase, table=True):
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)

    created_at: datetime | None = Field(
        default_factory=get_datetime_utc
    )

    # 分类用 VARCHAR + CHECK 约束存储，不使用 PostgreSQL enum 类型，
    # 与 models_ecommerce.py 的枚举约定保持一致，便于后续演进。
    category: KnowledgeBaseCategory = Field(
        default=KnowledgeBaseCategory.other,
        sa_column=sa.Column(
            sa.Enum(
                KnowledgeBaseCategory,
                native_enum=False,
                create_constraint=True,
                name="ck_knowledgebase_category",
                values_callable=lambda enum_cls: [item.value for item in enum_cls],
                length=32,
            ),
            nullable=False,
            default=KnowledgeBaseCategory.other,
            server_default=KnowledgeBaseCategory.other.value,
        ),
    )

    owner_id: uuid.UUID = Field(
        foreign_key="user.id",
        nullable=False,
        ondelete="CASCADE",
    )

    owner: User | None = Relationship(
        back_populates="knowledge_bases"
    )

    documents: list[Document] = Relationship(
        back_populates="knowledge_base",
        cascade_delete=True,
    )


class KnowledgeBasePublic(KnowledgeBaseBase):
    id: uuid.UUID
    owner_id: uuid.UUID
    # 分类对外可见，供前端按"产品资料/定价策略/经营规范/历史报告"分组展示
    category: KnowledgeBaseCategory = KnowledgeBaseCategory.other
    created_at: datetime | None = None


class KnowledgeBasesPublic(SQLModel):
    data: list[KnowledgeBasePublic]
    count: int


class DocumentBase(SQLModel):
    filename: str = Field(max_length=500)
    content_type: str | None = Field(default=None, max_length=255)
    size: int | None = None

class Document(DocumentBase, table=True):
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)

    created_at: datetime | None = Field(
        default_factory=get_datetime_utc
    )

    # 文件在服务器上的相对存储路径
    storage_path: str = Field(max_length=1000)

    # 文档版本标识（如 "2026Q4-v2"），由上传方填写；为空表示未标注版本
    version: str | None = Field(default=None, max_length=64)

    # 规则/资料的失效时间（UTC）；为空表示长期有效。
    # 检索仍会返回过期文档，但会标记 is_expired，避免被当作现行规则。
    effective_until: datetime | None = Field(default=None)

    knowledge_base_id: uuid.UUID = Field(
        foreign_key="knowledgebase.id",
        nullable=False,
        ondelete="CASCADE",
    )

    knowledge_base: KnowledgeBase | None = Relationship(
        back_populates="documents"
    )
    chunks: list[DocumentChunk] = Relationship(
        back_populates="document",
        cascade_delete=True,
    )

class DocumentPublic(DocumentBase):
    id: uuid.UUID
    knowledge_base_id: uuid.UUID
    # 版本与有效期对外可见，前端据此提示"该规则已过期"
    version: str | None = None
    effective_until: datetime | None = None
    created_at: datetime | None = None


class DocumentsPublic(SQLModel):
    data: list[DocumentPublic]
    count: int


class DocumentChunk(SQLModel, table=True):
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)

    document_id: uuid.UUID = Field(
        foreign_key="document.id",
        nullable=False,
        ondelete="CASCADE",
    )

    chunk_index: int = Field(nullable=False)

    content: str = Field(
        sa_column=Column(Text, nullable=False)
    )

    character_count: int = Field(nullable=False)

    created_at: datetime | None = Field(
        default_factory=get_datetime_utc
    )

    document: Document | None = Relationship(
        back_populates="chunks"
    )


class DocumentChunkPublic(SQLModel):
    id: uuid.UUID
    document_id: uuid.UUID
    chunk_index: int
    content: str
    character_count: int
    created_at: datetime | None = None


class DocumentChunksPublic(SQLModel):
    data: list[DocumentChunkPublic]
    count: int

class KnowledgeBaseSearchRequest(SQLModel):
    query: str = Field(min_length=1, max_length=2000)
    limit: int = Field(default=5, ge=1, le=20)


class RetrievedChunkPublic(SQLModel):
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    content: str
    character_count: int
    score: float
    # 文档来源与片段定位（EC-034）：前端据此展示"出自哪个文件第几段"
    filename: str | None = None
    chunk_index: int | None = None
    # 知识库分类、文档版本与失效时间；is_expired 提示该规则已过期
    category: str | None = None
    version: str | None = None
    effective_until: datetime | None = None
    is_expired: bool = False

class KnowledgeBaseAgentRequest(SQLModel):
    session_id: uuid.UUID
    query: str = Field(min_length=1, max_length=2000)

class KnowledgeBaseSearchResponse(SQLModel):
    data: list[RetrievedChunkPublic]
    count: int


class KnowledgeBaseAskResponse(SQLModel):
    answer: str
    sources: list[RetrievedChunkPublic]


class ConversationBase(SQLModel):
    title: str = Field(default="新建对话", min_length=1, max_length=255)


class Conversation(ConversationBase, table=True):
    """用户与知识库之间的一段 Agent 对话。"""

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        primary_key=True,
    )

    owner_id: uuid.UUID = Field(
        foreign_key="user.id",
        nullable=False,
        ondelete="CASCADE",
        index=True,
    )

    knowledge_base_id: uuid.UUID = Field(
        foreign_key="knowledgebase.id",
        nullable=False,
        ondelete="CASCADE",
        index=True,
    )

    created_at: datetime = Field(
        default_factory=get_datetime_utc,
        nullable=False,
    )

    updated_at: datetime = Field(
        default_factory=get_datetime_utc,
        nullable=False,
    )


class ConversationCreate(SQLModel):
    title: str = Field(
        default="新建对话",
        min_length=1,
        max_length=255,
    )


class ConversationUpdate(SQLModel):
    title: str | None = Field(
        default=None,
        min_length=1,
        max_length=255,
    )


class ConversationPublic(ConversationBase):
    id: uuid.UUID
    knowledge_base_id: uuid.UUID
    created_at: datetime
    updated_at: datetime


class ConversationCreateRequest(SQLModel):
    knowledge_base_id: uuid.UUID
    title: str = Field(default="新建对话", min_length=1, max_length=200)


class ConversationUpdateRequest(SQLModel):
    title: str = Field(min_length=1, max_length=200)


class ConversationsPublic(SQLModel):
    data: list[ConversationPublic]
    count: int


class ConversationMessagePublic(SQLModel):
    type: str
    content: str


# --- EC-035 经营分析会话 -----------------------------------------------------


class AnalysisConversationBase(SQLModel):
    """经营分析会话基础字段；会话不绑定知识库，仅归属用户。"""

    title: str = Field(default="新建分析", min_length=1, max_length=255)
    target_kind: Literal["product", "competitor_product"] | None = None
    target_id: uuid.UUID | None = None
    target_name: str | None = Field(default=None, max_length=255)


class AnalysisConversation(AnalysisConversationBase, table=True):
    """用户与经营分析 Agent 之间的一段对话。

    与知识库会话（Conversation）分开建表：经营分析不绑定知识库，
    且 Checkpointer thread_id 命名空间独立，避免两种 Agent 混用历史。
    """

    __tablename__ = "analysis_conversation"

    target_kind: str | None = Field(default=None, max_length=32)

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        primary_key=True,
    )

    owner_id: uuid.UUID = Field(
        foreign_key="user.id",
        nullable=False,
        ondelete="CASCADE",
        index=True,
    )

    created_at: datetime = Field(
        default_factory=get_datetime_utc,
        nullable=False,
    )

    updated_at: datetime = Field(
        default_factory=get_datetime_utc,
        nullable=False,
    )


class AnalysisConversationPublic(AnalysisConversationBase):
    id: uuid.UUID
    created_at: datetime
    updated_at: datetime


class AnalysisConversationUpdateRequest(SQLModel):
    title: str = Field(min_length=1, max_length=255)


class AnalysisConversationsPublic(SQLModel):
    data: list[AnalysisConversationPublic]
    count: int


class AnalysisAgentRequest(SQLModel):
    """经营分析 Agent 请求：问题与所属分析会话。"""

    query: str = Field(min_length=1, max_length=2000)
    session_id: uuid.UUID


class AnalysisAgentAskResponse(SQLModel):
    """经营分析 Agent 非流式响应：结论、证据引用与工具调用摘要。"""

    answer: str
    report: dict | None = None
    tool_calls: list[dict] = Field(default_factory=list)


# 电商领域模型（EC-003）注册到同一 Metadata，供 Alembic autogenerate 识别
# 审批 / 执行模型（EC-041、EC-042）同样需要注册，否则 Alembic 看不到这两张表
# 审计日志（EC-043）注册
import app.models_approval  # noqa: E402,F401
import app.models_audit  # noqa: E402,F401
import app.models_ecommerce  # noqa: E402,F401

# 经营分析脱敏数据表（SKU 别名映射、每轮揭示表）
import app.domains.analysis.masking_models  # noqa: E402,F401
