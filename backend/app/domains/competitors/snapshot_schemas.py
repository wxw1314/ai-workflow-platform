"""竞品价格快照 Schema（EC-021）。

口径：price 是观测到的实际展示价（可能含促销），list_price 是划线价，二者分开保存；
缺失字段为 None，不补 0；币种必须显式给出，不使用默认值；
source_ref 与原始内容视为不可信数据，只限长度并拒绝控制字符，不访问、不抓取。
"""

import re
import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models_ecommerce import SnapshotStatus, SourceType

MAX_SOURCE_REF_LENGTH = 512
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


class SnapshotWrite(BaseModel):
    """内部写入输入（本 EC 不开放 HTTP 写接口，由后续采集/导入 EC 调用）。"""

    observed_at: datetime
    # 价格必须为正；0 与负数视为异常数据，拒绝而不是存成事实
    price: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    list_price: Decimal | None = Field(
        default=None, gt=0, max_digits=12, decimal_places=2
    )
    currency: str
    rating: Decimal | None = Field(default=None, ge=0, le=5, max_digits=3, decimal_places=2)
    review_count: int | None = Field(default=None, ge=0)
    status: SnapshotStatus = SnapshotStatus.ok
    source_type: SourceType
    source_ref: str | None = Field(default=None, max_length=MAX_SOURCE_REF_LENGTH)
    source_updated_at: datetime | None = None
    collected_at: datetime | None = None
    # 可选：关联采集批次；不传时与已有调用方完全兼容
    collection_run_id: uuid.UUID | None = None

    @field_validator("currency")
    @classmethod
    def _currency(cls, v: str) -> str:
        v = v.strip().upper()
        if not _CURRENCY_RE.match(v):
            raise ValueError("currency must be a 3-letter ISO code")
        return v

    @field_validator("source_ref")
    @classmethod
    def _source_ref(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if _CONTROL_CHARS.search(v):
            raise ValueError("source_ref must not contain control characters")
        return v or None

    @model_validator(mode="after")
    def _check(self) -> SnapshotWrite:
        for name in ("observed_at", "source_updated_at", "collected_at"):
            ts = getattr(self, name)
            if ts is not None and (ts.tzinfo is None or ts.utcoffset() is None):
                raise ValueError(f"{name} must be timezone-aware")
        if self.status != SnapshotStatus.ok and (
            self.price is not None or self.list_price is not None
        ):
            raise ValueError("non-ok snapshot must not carry price values")
        if (
            self.price is not None
            and self.list_price is not None
            and self.list_price < self.price
        ):
            raise ValueError("list_price must not be lower than price")
        return self


class CompetitorSnapshotPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    competitor_product_id: uuid.UUID
    price: Decimal | None
    list_price: Decimal | None
    currency: str
    rating: Decimal | None
    review_count: int | None
    status: SnapshotStatus
    observed_at: datetime
    source_updated_at: datetime | None
    collected_at: datetime
    source_type: SourceType
    source_ref: str | None
    is_demo: bool
    # 同一观测时刻存在价格口径不一致的多来源 ok 快照时为 True；不择一、不合并
    conflict: bool = False


class CompetitorSnapshotsPublic(BaseModel):
    data: list[CompetitorSnapshotPublic]
    count: int


class SnapshotWriteResult(BaseModel):
    snapshot_id: uuid.UUID
    # inserted：新写入；skipped：幂等键已存在，未覆盖
    outcome: str
    # skipped 且已存在记录与本次输入的价格口径不同时为 True（只标记，不更新）
    differs: bool = False
