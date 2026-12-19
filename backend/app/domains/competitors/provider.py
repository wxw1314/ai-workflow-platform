"""竞品数据源 Provider 协议、配置、注册表与快照映射（EC-024）。

边界：
- Provider 只读取来源并返回标准 DTO，不写库、不持有 Session、不拥有业务写权限；
- 异步接口带硬超时；调用方应在关闭 DB 会话后再 await，写快照时用短会话；
- 业务层只依赖 ProviderObservation，不依赖平台原始字段。
"""

import asyncio
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from app.domains.competitors.provider_schemas import (
    ProviderError,
    ProviderObservation,
    ProviderRequest,
    ProviderTimeoutError,
    ProviderUnsupportedError,
)
from app.domains.competitors.snapshot_schemas import SnapshotWrite
from app.models_ecommerce import SourceType


@dataclass(frozen=True)
class ProviderConfig:
    """单个来源的独立配置。密钥不放这里，由服务端 settings 注入具体实现。"""

    key: str
    allowed_hosts: frozenset[str] = field(default_factory=frozenset)
    # 单次尝试的网络硬超时；限流排队不计入这个预算
    timeout_seconds: float = 10.0
    max_attempts: int = 3
    # 每个来源独立限流：每 rate_period_seconds 最多 rate_limit 次请求
    rate_limit: int = 10
    rate_period_seconds: float = 1.0
    # 本地限流排队的最长等待；超出即返回 rate_limited，而不是超时
    queue_timeout_seconds: float = 5.0
    # 重试退避上限，同时用于计算整次调用的安全截止时间
    retry_max_delay_seconds: float = 4.0
    max_response_bytes: int = 1_000_000

    def __post_init__(self) -> None:
        if not self.key:
            raise ValueError("provider key required")
        if not 0 < self.timeout_seconds <= 60:
            raise ValueError("timeout_seconds must be in (0, 60]")
        if not 1 <= self.max_attempts <= 5:
            raise ValueError("max_attempts must be in [1, 5]")
        if self.rate_limit < 1 or self.rate_period_seconds <= 0:
            raise ValueError("invalid rate limit")
        if not 0 < self.queue_timeout_seconds <= 120:
            raise ValueError("queue_timeout_seconds must be in (0, 120]")
        if not 0 < self.retry_max_delay_seconds <= 60:
            raise ValueError("retry_max_delay_seconds must be in (0, 60]")

    def total_deadline_seconds(self) -> float:
        """整次调用的安全上限：排队预算 + 各次尝试预算 + 重试退避预算 + 余量。

        限流排队有独立预算，不会挤占网络超时；该截止时间只用于兜底
        不遵守自身配置的 Provider 实现。
        """
        attempts = self.max_attempts
        return (
            self.queue_timeout_seconds
            + attempts * self.timeout_seconds
            + (attempts - 1) * self.retry_max_delay_seconds
            + 1.0
        )


@runtime_checkable
class CompetitorPriceProvider(Protocol):
    """可替换的数据源协议。"""

    @property
    def config(self) -> ProviderConfig: ...

    async def fetch(self, request: ProviderRequest) -> ProviderObservation: ...


class ProviderRegistry:
    """按 key 查找已注册 Provider；未注册即拒绝，不接受动态地址。"""

    def __init__(self) -> None:
        self._providers: dict[str, CompetitorPriceProvider] = {}

    def register(self, provider: CompetitorPriceProvider) -> None:
        key = provider.config.key
        if key in self._providers:
            raise ValueError(f"provider already registered: {key}")
        self._providers[key] = provider

    def get(self, key: str) -> CompetitorPriceProvider:
        try:
            return self._providers[key]
        except KeyError:
            raise ProviderUnsupportedError("provider not registered") from None

    def keys(self) -> list[str]:
        return sorted(self._providers)


async def fetch_observation(
    registry: ProviderRegistry, request: ProviderRequest
) -> ProviderObservation:
    """统一入口：按 key 取 Provider，施加安全截止时间；只抛 ProviderError 子类。

    截止时间由 ProviderConfig 推导（排队 + 各次尝试 + 退避），因此正常的
    限流排队与重试不会被误判为超时；只有实现不遵守配置时才会命中兜底。
    """
    provider = registry.get(request.provider_key)
    try:
        async with asyncio.timeout(provider.config.total_deadline_seconds()):
            return await provider.fetch(request)
    except TimeoutError:
        raise ProviderTimeoutError("provider exceeded total deadline") from None
    except ProviderError:
        raise


def to_snapshot_write(
    obs: ProviderObservation,
    *,
    source_ref: str | None = None,
) -> SnapshotWrite:
    """标准输出 → SnapshotWrite。source_type 固定为 provider，错误详情不入快照。"""
    return SnapshotWrite(
        observed_at=obs.observed_at,
        price=obs.price,
        list_price=obs.list_price,
        currency=obs.currency,
        rating=obs.rating,
        review_count=obs.review_count,
        status=obs.status,
        source_type=SourceType.provider,
        source_ref=source_ref if source_ref is not None else obs.source_ref,
        source_updated_at=obs.source_updated_at,
    )
