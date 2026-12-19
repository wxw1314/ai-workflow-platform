"""EC-031 只读查询门面契约。

统一 Agent/API 复用的身份上下文、时间范围、分页参数和结果信封。
本模块只定义契约与校验，不访问数据库。
"""

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    computed_field,
    model_validator,
)

# 单次查询允许的最大跨度与返回数量，所有只读查询共用一处上限。
MAX_QUERY_RANGE_DAYS = 366
DEFAULT_PAGE_LIMIT = 20
MAX_PAGE_LIMIT = 100


class QueryErrorCode(StrEnum):
    """统一错误码，供 API 映射 HTTP 状态与 Agent 判断是否可重试。"""

    not_found = "not_found"  # 不存在或不属于当前租户
    invalid_range = "invalid_range"  # 时间范围颠倒或超限
    invalid_argument = "invalid_argument"  # 分页、筛选等参数非法
    result_too_large = "result_too_large"  # 结果规模超上限，需缩小范围
    database_unavailable = "database_unavailable"  # 数据库超时或不可用
    session_target_mismatch = "session_target_mismatch"  # 调用超出会话绑定对象范围


@dataclass(frozen=True, slots=True)
class SessionTarget:
    """会话绑定对象；由路由层从会话记录构造，工具守卫据此限制查询范围。"""

    kind: str  # "product" | "competitor_product"
    id: uuid.UUID
    available: bool = True
    name: str | None = None


class QueryError(Exception):
    """门面统一异常；上游 Service 的异常在门面层转换为本类型。"""

    def __init__(self, code: QueryErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class QueryContext:
    """服务端可信身份上下文。

    owner_id 只能来自认证结果，不接受前端或模型传入的
    user_id / tenant_id；门面不会从请求参数中读取归属字段。
    """

    owner_id: uuid.UUID
    # 仅由服务端根据认证用户的 is_superuser 设置；模型/前端无法传入。
    view_all: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.owner_id, uuid.UUID):
            raise QueryError(
                QueryErrorCode.invalid_argument,
                "owner_id must be a UUID from the trusted auth context",
            )
        if not isinstance(self.view_all, bool):
            raise QueryError(
                QueryErrorCode.invalid_argument,
                "view_all must be a boolean from the trusted auth context",
            )

    @classmethod
    def for_owner(
        cls, owner_id: uuid.UUID, *, view_all: bool = False
    ) -> QueryContext:
        return cls(owner_id=owner_id, view_all=view_all)


class PageParams(BaseModel):
    """分页参数：skip 从 0 开始，limit 有硬上限，非法值直接拒绝。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    skip: int = Field(default=0, ge=0)
    limit: int = Field(default=DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT)


class QueryPeriod(BaseModel):
    """查询覆盖的时间范围。

    granularity=day 时表示业务日闭区间换算出的 UTC 半开区间，
    granularity=instant 时表示显式给定的 UTC 半开区间。
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    start: AwareDatetime
    end: AwareDatetime
    granularity: Literal["day", "instant"]

    @model_validator(mode="after")
    def check_order(self) -> QueryPeriod:
        if self.end <= self.start:
            raise ValueError("period end must be later than start")
        return self


class QueryEnvelope(BaseModel):
    """所有查询共用的外层结构，保证 Agent/API 消费方式一致。"""

    model_config = ConfigDict(extra="forbid")

    source: str = Field(description="数据来源标识，如 products、sales.aggregate")
    period: QueryPeriod | None = Field(default=None, description="查询覆盖的时间范围")
    is_empty: bool = Field(default=False, description="是否无可用数据（不是 0）")
    missing_fields: tuple[str, ...] = Field(
        default=(), description="本次结果缺失的字段，缺失不补 0"
    )
    notes: tuple[str, ...] = Field(default=(), description="空结果、口径或数据质量说明")


class QueryPage[T](QueryEnvelope):
    """分页结果：items 为当前页，total 为过滤后的总数。"""

    items: list[T]
    total: int = Field(ge=0)
    skip: int = Field(ge=0)
    limit: int = Field(ge=1)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def truncated(self) -> bool:
        """过滤后仍有未返回的记录时为 True；不静默截断。"""
        return self.skip + len(self.items) < self.total


class QueryValue[T](QueryEnvelope):
    """聚合类结果：整个查询对应一个值，不适用分页。"""

    value: T


def validate_date_range(date_from: date, date_to: date) -> int:
    """校验业务日闭区间，返回天数；非法时抛 invalid_range。"""
    if date_to < date_from:
        raise QueryError(
            QueryErrorCode.invalid_range, "date_to must not be earlier than date_from"
        )
    days = (date_to - date_from).days + 1
    if days > MAX_QUERY_RANGE_DAYS:
        raise QueryError(
            QueryErrorCode.invalid_range,
            f"date range must not exceed {MAX_QUERY_RANGE_DAYS} days",
        )
    return days


def validate_time_window(start: datetime, end: datetime) -> None:
    """校验 UTC 半开区间 [start, end)，非法时抛 invalid_range。"""
    if start.tzinfo is None or start.utcoffset() is None:
        raise QueryError(
            QueryErrorCode.invalid_range, "range bounds must be timezone-aware"
        )
    if end.tzinfo is None or end.utcoffset() is None:
        raise QueryError(
            QueryErrorCode.invalid_range, "range bounds must be timezone-aware"
        )
    if end <= start:
        raise QueryError(QueryErrorCode.invalid_range, "end must be later than start")
    if end - start > timedelta(days=MAX_QUERY_RANGE_DAYS):
        raise QueryError(
            QueryErrorCode.invalid_range,
            f"range must not exceed {MAX_QUERY_RANGE_DAYS} days",
        )
