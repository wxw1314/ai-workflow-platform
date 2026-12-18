"""经营分析脱敏数据表：SKU 别名映射与每轮揭示表。

两张表只服务 Agent 脱敏/反脱敏：
- analysis_sku_aliases：别名 ↔ 加密后的真实 SKU，按租户隔离。
- analysis_turn_reveals：按会话线程 + 轮次加密保存原始工具 payload 与揭示表，
  供历史回看时重建真实证据。
"""

import uuid
from datetime import datetime

from sqlalchemy import Column, LargeBinary, UniqueConstraint
from sqlmodel import Field, SQLModel

from app.models import get_datetime_utc


class AnalysisSkuAlias(SQLModel, table=True):
    __tablename__ = "analysis_sku_aliases"
    __table_args__ = (
        UniqueConstraint("owner_id", "alias", name="uq_analysis_sku_aliases_owner_alias"),
        UniqueConstraint("owner_id", "sku_hmac", name="uq_analysis_sku_aliases_owner_hmac"),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_id: uuid.UUID = Field(foreign_key="user.id", nullable=False, ondelete="CASCADE")
    alias: str = Field(max_length=40, nullable=False)
    sku_ciphertext: bytes = Field(sa_column=Column(LargeBinary, nullable=False))
    sku_hmac: str = Field(max_length=64, nullable=False)
    created_at: datetime = Field(default_factory=get_datetime_utc, nullable=False)


class AnalysisTurnReveal(SQLModel, table=True):
    __tablename__ = "analysis_turn_reveals"
    __table_args__ = (
        UniqueConstraint(
            "thread_id", "turn_seq", name="uq_analysis_turn_reveals_thread_turn"
        ),
    )

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    owner_id: uuid.UUID = Field(foreign_key="user.id", nullable=False, ondelete="CASCADE")
    thread_id: str = Field(max_length=128, nullable=False)
    turn_seq: int = Field(nullable=False)
    payload_ciphertext: bytes = Field(sa_column=Column(LargeBinary, nullable=False))
    created_at: datetime = Field(default_factory=get_datetime_utc, nullable=False)
