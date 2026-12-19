"""竞品数据源 Provider 协议的输入/输出 DTO 与错误类型（EC-024）。

业务层只依赖这里的标准字段，不依赖任何平台原始字段。
ProviderRequest 不接受 URL：目标地址由 Provider 配置与固定路径决定。
"""

import ipaddress
import re
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models_ecommerce import SnapshotStatus

MAX_EXTERNAL_ID_LENGTH = 128
MAX_ERROR_MESSAGE_LENGTH = 200
_EXTERNAL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]*$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


class ProviderRequest(BaseModel):
    """Provider 输入：只含来源内的商品标识，禁止 URL/路径片段。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider_key: str = Field(min_length=1, max_length=64)
    external_id: str = Field(min_length=1, max_length=MAX_EXTERNAL_ID_LENGTH)

    @field_validator("external_id")
    @classmethod
    def _external_id(cls, v: str) -> str:
        v = v.strip()
        # 白名单字符：不含 / : ? # @ 空白与控制字符，避免被拼成任意目标
        if not _EXTERNAL_ID_RE.match(v) or ".." in v:
            raise ValueError("external_id contains illegal characters")
        # IP 字面量不是合法来源内标识，直接拒绝（纵深防御）
        try:
            ipaddress.ip_address(v)
        except ValueError:
            return v
        raise ValueError("external_id must not be an IP literal")


class ProviderObservation(BaseModel):
    """Provider 标准化输出，可无损映射为 SnapshotWrite。缺失字段为 None，不补 0。"""

    model_config = ConfigDict(frozen=True)

    status: SnapshotStatus
    observed_at: datetime
    currency: str
    price: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    list_price: Decimal | None = Field(
        default=None, gt=0, max_digits=12, decimal_places=2
    )
    rating: Decimal | None = Field(default=None, ge=0, le=5, max_digits=3, decimal_places=2)
    review_count: int | None = Field(default=None, ge=0)
    source_updated_at: datetime | None = None
    source_ref: str | None = Field(default=None, max_length=512)
    error_code: str | None = Field(default=None, max_length=64)
    error_message: str | None = Field(default=None, max_length=MAX_ERROR_MESSAGE_LENGTH)

    @field_validator("currency")
    @classmethod
    def _currency(cls, v: str) -> str:
        v = v.strip().upper()
        if not _CURRENCY_RE.match(v):
            raise ValueError("currency must be a 3-letter ISO code")
        return v

    @model_validator(mode="after")
    def _check(self) -> ProviderObservation:
        for name in ("observed_at", "source_updated_at"):
            ts = getattr(self, name)
            if ts is not None and (ts.tzinfo is None or ts.utcoffset() is None):
                raise ValueError(f"{name} must be timezone-aware")
        if self.status != SnapshotStatus.ok and (
            self.price is not None or self.list_price is not None
        ):
            raise ValueError("non-ok observation must not carry price values")
        if self.status == SnapshotStatus.ok and self.price is None:
            raise ValueError("ok observation requires price")
        if (
            self.price is not None
            and self.list_price is not None
            and self.list_price < self.price
        ):
            raise ValueError("list_price must not be lower than price")
        return self


class ProviderError(Exception):
    """Provider 错误基类：message 面向日志，不得包含密钥或完整响应体。"""

    code = "provider_error"
    retryable = False

    def __init__(self, message: str = "") -> None:
        super().__init__(message[:MAX_ERROR_MESSAGE_LENGTH])


class ProviderTimeoutError(ProviderError):
    code = "timeout"
    retryable = True


class _RetryAfterHeaders:
    """适配 retry_service.get_retry_after_seconds 读取的 headers 结构。"""

    def __init__(self, seconds: float) -> None:
        self.headers = {"retry-after": str(seconds)}


class ProviderRateLimitedError(ProviderError):
    code = "rate_limited"
    retryable = True

    def __init__(self, message: str = "", retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after
        # 让共享重试器按来源给出的 Retry-After 退避（仍受 max_delay 上限约束）
        if retry_after is not None:
            self.response = _RetryAfterHeaders(retry_after)


class ProviderSchemaError(ProviderError):
    """来源响应结构变化或字段类型非法。"""

    code = "schema_changed"


class ProviderUnsupportedError(ProviderError):
    code = "unsupported"


class ProviderBlockedError(ProviderError):
    """请求被本地安全策略拒绝（URL、域名、IP、重定向、TLS 等）。"""

    code = "blocked"


class ProviderUnavailableError(ProviderError):
    """来源 5xx 或网络不可达。"""

    code = "unavailable"
    retryable = True
