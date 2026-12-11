"""EC-024 竞品数据源 Provider 接口测试。

覆盖：协议契约、DTO 校验与快照映射、注册表、SSRF 拒绝、allowlist、重定向、
超时、429 限流、结构变化、空结果、部分字段缺失、每来源独立限流、重试次数、
业务层不依赖平台字段（AST 静态检查）。

项目未安装 pytest-asyncio，异步用例统一用 asyncio.run 驱动。
"""

import ast
import asyncio
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from app.domains.competitors.provider import (
    ProviderConfig,
    ProviderRegistry,
    fetch_observation,
    to_snapshot_write,
)
from app.domains.competitors.provider_http import (
    HttpProvider,
    SlidingWindowLimiter,
    is_public_ip,
    validate_base_url,
)
from app.domains.competitors.provider_schemas import (
    ProviderBlockedError,
    ProviderObservation,
    ProviderRateLimitedError,
    ProviderRequest,
    ProviderSchemaError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    ProviderUnsupportedError,
)
from app.models_ecommerce import SnapshotStatus, SourceType
from app.services.retry_service import get_retry_after_seconds

OBSERVED = datetime(2026, 11, 1, 0, 0, tzinfo=UTC)
AUTHOR = Path(__file__).parents[2] / "app" / "domains" / "competitors"


# ---------------------------------------------------------------- 测试替身


class FakeProvider:
    def __init__(self, config: ProviderConfig, observation: ProviderObservation) -> None:
        self._config = config
        self._observation = observation
        self.calls = 0

    @property
    def config(self) -> ProviderConfig:
        return self._config

    async def fetch(self, request: ProviderRequest) -> ProviderObservation:
        self.calls += 1
        return self._observation


class SlowProvider(FakeProvider):
    def __init__(self, config: ProviderConfig) -> None:
        super().__init__(config, ok_observation())
        self._config = ProviderConfig(
            key="slow",
            timeout_seconds=0.1,
            max_attempts=1,
            queue_timeout_seconds=0.01,
            retry_max_delay_seconds=0.01,
        )

    async def fetch(self, request: ProviderRequest) -> ProviderObservation:
        await asyncio.sleep(3)
        return self._observation


class JsonProvider(HttpProvider):
    """最小子类：透传 payload 里的标准字段。"""

    def parse(self, payload: Any, request: ProviderRequest) -> ProviderObservation:
        if payload is None:
            return ProviderObservation(
                status=SnapshotStatus.missing,
                observed_at=OBSERVED,
                currency="CNY",
            )
        if not isinstance(payload, dict) or "price" not in payload:
            raise ProviderSchemaError("missing price field")
        return ProviderObservation(
            status=SnapshotStatus.ok,
            observed_at=OBSERVED,
            currency=payload.get("currency", "CNY"),
            price=Decimal(str(payload["price"])),
            list_price=(
                Decimal(str(payload["list_price"])) if "list_price" in payload else None
            ),
            source_ref=payload.get("id"),
        )


def ok_observation(**overrides: Any) -> ProviderObservation:
    data: dict[str, Any] = {
        "status": SnapshotStatus.ok,
        "observed_at": OBSERVED,
        "currency": "CNY",
        "price": Decimal("99.00"),
        "list_price": Decimal("129.00"),
        "rating": Decimal("4.50"),
        "review_count": 12,
        "source_ref": "shop-1:item-9",
    }
    data.update(overrides)
    return ProviderObservation(**data)


async def _public_resolver(host: str) -> list[str]:  # noqa: ARG001
    return ["93.184.216.34"]


async def _private_resolver(host: str) -> list[str]:  # noqa: ARG001
    return ["127.0.0.1"]


def make_provider(
    handler: Any,
    *,
    key: str = "shop",
    allowed_hosts: frozenset[str] = frozenset({"api.shop.example"}),
    resolver: Any = _public_resolver,
    **kwargs: Any,
) -> JsonProvider:
    config = ProviderConfig(key=key, allowed_hosts=allowed_hosts, **kwargs)
    return JsonProvider(
        config,
        "https://api.shop.example",
        transport=httpx.MockTransport(handler),
        resolver=resolver,
        limiter=SlidingWindowLimiter(100, 1),
    )


def run(coro: Any) -> Any:
    return asyncio.run(coro)


# ---------------------------------------------------------------- 契约：输入


def test_request_accepts_plain_external_id() -> None:
    req = ProviderRequest(provider_key="shop", external_id="ABC-123_x.y")
    assert req.external_id == "ABC-123_x.y"


@pytest.mark.parametrize(
    "bad",
    [
        "http://127.0.0.1",
        "https://evil.example/x",
        "127.0.0.1",
        "a/b",
        "a?x=1",
        "a#frag",
        "user@host",
        "a b",
        "..",
        "a..b",
        "-lead",
        "",
        "x" * 200,
    ],
)
def test_request_rejects_url_like_external_id(bad: str) -> None:
    with pytest.raises(ValidationError):
        ProviderRequest(provider_key="shop", external_id=bad)


def test_request_forbids_extra_fields() -> None:
    with pytest.raises(ValidationError):
        ProviderRequest(provider_key="shop", external_id="a1", url="https://x")  # type: ignore[call-arg]


# ---------------------------------------------------------------- 契约：输出


def test_observation_rejects_price_when_not_ok() -> None:
    with pytest.raises(ValidationError):
        ProviderObservation(
            status=SnapshotStatus.error,
            observed_at=OBSERVED,
            currency="CNY",
            price=Decimal("1.00"),
        )


def test_observation_requires_price_when_ok() -> None:
    with pytest.raises(ValidationError):
        ProviderObservation(
            status=SnapshotStatus.ok, observed_at=OBSERVED, currency="CNY"
        )


def test_observation_rejects_naive_timestamp() -> None:
    with pytest.raises(ValidationError):
        ProviderObservation(
            status=SnapshotStatus.ok,
            observed_at=datetime(2026, 11, 1),
            currency="CNY",
            price=Decimal("1.00"),
        )


@pytest.mark.parametrize("bad", ["CN", "CNYY", "12$"])
def test_observation_rejects_bad_currency(bad: str) -> None:
    with pytest.raises(ValidationError):
        ProviderObservation(
            status=SnapshotStatus.ok,
            observed_at=OBSERVED,
            currency=bad,
            price=Decimal("1.00"),
        )  # type: ignore[arg-type]


def test_observation_allows_partial_fields() -> None:
    obs = ProviderObservation(
        status=SnapshotStatus.ok,
        observed_at=OBSERVED,
        currency="usd",
        price=Decimal("10.00"),
    )
    assert obs.currency == "USD"
    assert obs.list_price is None and obs.rating is None and obs.review_count is None


def test_observation_rejects_negative_price() -> None:
    with pytest.raises(ValidationError):
        ProviderObservation(
            status=SnapshotStatus.ok,
            observed_at=OBSERVED,
            currency="CNY",
            price=Decimal("-1.00"),
        )


# ---------------------------------------------------------------- 快照映射


def test_to_snapshot_write_maps_standard_fields() -> None:
    write = to_snapshot_write(ok_observation())
    assert write.status is SnapshotStatus.ok
    assert write.source_type is SourceType.provider
    assert write.price == Decimal("99.00")
    assert write.list_price == Decimal("129.00")
    assert write.currency == "CNY"
    assert write.observed_at == OBSERVED
    assert write.source_ref == "shop-1:item-9"


def test_to_snapshot_write_keeps_missing_none() -> None:
    obs = ProviderObservation(
        status=SnapshotStatus.missing, observed_at=OBSERVED, currency="CNY"
    )
    write = to_snapshot_write(obs)
    assert write.price is None and write.list_price is None
    assert write.status is SnapshotStatus.missing


def test_to_snapshot_write_allows_source_ref_override() -> None:
    write = to_snapshot_write(ok_observation(), source_ref="provider:shop")
    assert write.source_ref == "provider:shop"


def test_to_snapshot_write_drops_error_details() -> None:
    obs = ProviderObservation(
        status=SnapshotStatus.error,
        observed_at=OBSERVED,
        currency="CNY",
        error_code="schema_changed",
        error_message="boom",
    )
    write = to_snapshot_write(obs)
    assert not hasattr(write, "error_message")


# ---------------------------------------------------------------- 注册表/边界


def test_registry_rejects_unknown_provider() -> None:
    registry = ProviderRegistry()
    with pytest.raises(ProviderUnsupportedError):
        run(
            fetch_observation(
                registry, ProviderRequest(provider_key="nope", external_id="a1")
            )
        )


def test_registry_rejects_duplicate_registration() -> None:
    registry = ProviderRegistry()
    registry.register(FakeProvider(ProviderConfig(key="shop"), ok_observation()))
    with pytest.raises(ValueError):
        registry.register(FakeProvider(ProviderConfig(key="shop"), ok_observation()))
    assert registry.keys() == ["shop"]


def test_fetch_observation_returns_provider_output() -> None:
    registry = ProviderRegistry()
    registry.register(FakeProvider(ProviderConfig(key="shop"), ok_observation()))
    obs = run(
        fetch_observation(
            registry, ProviderRequest(provider_key="shop", external_id="a1")
        )
    )
    assert obs.price == Decimal("99.00")


def test_fetch_observation_enforces_hard_timeout() -> None:
    registry = ProviderRegistry()
    registry.register(SlowProvider(ProviderConfig(key="slow")))
    with pytest.raises(ProviderTimeoutError):
        run(
            fetch_observation(
                registry, ProviderRequest(provider_key="slow", external_id="a1")
            )
        )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"timeout_seconds": 0},
        {"timeout_seconds": 61},
        {"max_attempts": 0},
        {"max_attempts": 6},
        {"rate_limit": 0},
        {"rate_period_seconds": 0},
        {"queue_timeout_seconds": 0},
        {"queue_timeout_seconds": 121},
        {"retry_max_delay_seconds": 0},
    ],
)
def test_config_rejects_invalid_values(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        ProviderConfig(key="shop", **kwargs)


def test_config_requires_key() -> None:
    with pytest.raises(ValueError):
        ProviderConfig(key="")


# ---------------------------------------------------------------- SSRF 防护


@pytest.mark.parametrize(
    "base_url,allowed",
    [
        ("http://api.shop.example", frozenset({"api.shop.example"})),  # 仅 https
        ("https://user:pw@api.shop.example", frozenset({"api.shop.example"})),
        ("https://127.0.0.1", frozenset({"127.0.0.1"})),
        ("https://169.254.169.254", frozenset({"169.254.169.254"})),
        ("https://api.shop.example:8443", frozenset({"api.shop.example"})),
        ("https://other.example", frozenset({"api.shop.example"})),
        ("https://api.shop.example/?x=1", frozenset({"api.shop.example"})),
        ("file:///etc/passwd", frozenset({"api.shop.example"})),
        ("https://", frozenset({"api.shop.example"})),
    ],
)
def test_validate_base_url_rejects_unsafe(base_url: str, allowed: frozenset[str]) -> None:
    with pytest.raises(ProviderBlockedError):
        validate_base_url(base_url, allowed)


def test_validate_base_url_accepts_allowlisted_host() -> None:
    assert (
        validate_base_url("https://api.shop.example/v1", frozenset({"api.shop.example"}))
        == "api.shop.example"
    )


@pytest.mark.parametrize(
    "ip,expected",
    [
        ("93.184.216.34", True),
        ("8.8.8.8", True),
        ("127.0.0.1", False),
        ("10.0.0.5", False),
        ("169.254.169.254", False),
        ("192.168.1.1", False),
        ("::1", False),
        ("fc00::1", False),
        ("::ffff:127.0.0.1", False),
        ("224.0.0.1", False),
        ("not-an-ip", False),
    ],
)
def test_is_public_ip(ip: str, expected: bool) -> None:
    assert is_public_ip(ip) is expected


def test_provider_rejects_when_dns_resolves_private() -> None:
    provider = JsonProvider(
        ProviderConfig(key="shop", allowed_hosts=frozenset({"api.shop.example"})),
        "https://api.shop.example",
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"price": 1})),
        resolver=_private_resolver,
        limiter=SlidingWindowLimiter(100, 1),
    )
    with pytest.raises(ProviderBlockedError):
        run(provider.fetch(ProviderRequest(provider_key="shop", external_id="a1")))


def test_provider_rejects_localhost_base_url_at_construction() -> None:
    with pytest.raises(ProviderBlockedError):
        JsonProvider(
            ProviderConfig(key="shop", allowed_hosts=frozenset({"localhost"})),
            "https://localhost",
            resolver=_public_resolver,
        )


# ---------------------------------------------------------------- HTTP 行为


def _static(json_body: Any, status: int = 200) -> Any:
    return lambda request: httpx.Response(status, json=json_body)


def test_http_provider_parses_success() -> None:
    provider = make_provider(_static({"price": "99.00", "list_price": "129.00"}))
    obs = run(provider.fetch(ProviderRequest(provider_key="shop", external_id="a1")))
    assert obs.price == Decimal("99.00")
    assert obs.list_price == Decimal("129.00")


def test_http_provider_builds_url_from_fixed_template() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:  # noqa: ARG001
        seen.append(str(request.url))
        return httpx.Response(200, json={"price": "1.00"})

    provider = make_provider(handler)
    run(provider.fetch(ProviderRequest(provider_key="shop", external_id="a-1")))
    assert seen == ["https://api.shop.example/a-1"]


def test_http_provider_404_maps_to_missing() -> None:
    provider = make_provider(lambda r: httpx.Response(404))
    obs = run(provider.fetch(ProviderRequest(provider_key="shop", external_id="a1")))
    assert obs.status is SnapshotStatus.missing
    assert obs.price is None


def test_http_provider_redirect_is_blocked() -> None:
    provider = make_provider(
        lambda r: httpx.Response(302, headers={"location": "http://169.254.169.254/"})
    )
    with pytest.raises(ProviderBlockedError):
        run(provider.fetch(ProviderRequest(provider_key="shop", external_id="a1")))


def test_http_provider_429_raises_rate_limited_with_retry_after() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:  # noqa: ARG001
        calls.append(1)
        return httpx.Response(429, headers={"retry-after": "0"})

    provider = make_provider(handler, max_attempts=2)
    with pytest.raises(ProviderRateLimitedError) as exc:
        run(provider.fetch(ProviderRequest(provider_key="shop", external_id="a1")))
    assert exc.value.retry_after == 0.0
    assert exc.value.code == "rate_limited"
    assert len(calls) == 2  # 可重试，用满 max_attempts


def test_http_provider_timeout_is_retried_then_raises() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:  # noqa: ARG001
        calls.append(1)
        raise httpx.ConnectTimeout("timeout", request=request)

    provider = make_provider(handler, max_attempts=3, retry_max_delay_seconds=0.01)
    with pytest.raises(ProviderTimeoutError):
        run(provider.fetch(ProviderRequest(provider_key="shop", external_id="a1")))
    assert len(calls) == 3


def test_http_provider_5xx_retried_then_unavailable() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:  # noqa: ARG001
        calls.append(1)
        return httpx.Response(503)

    provider = make_provider(handler, max_attempts=2)
    with pytest.raises(ProviderUnavailableError):
        run(provider.fetch(ProviderRequest(provider_key="shop", external_id="a1")))
    assert len(calls) == 2


def test_http_provider_400_is_schema_error_without_retry() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:  # noqa: ARG001
        calls.append(1)
        return httpx.Response(400)

    provider = make_provider(handler, max_attempts=3, retry_max_delay_seconds=0.01)
    with pytest.raises(ProviderSchemaError):
        run(provider.fetch(ProviderRequest(provider_key="shop", external_id="a1")))
    assert len(calls) == 1


def test_http_provider_schema_change_raises_without_leaking_body() -> None:
    provider = make_provider(_static({"sku": "x"}))
    with pytest.raises(ProviderSchemaError) as exc:
        run(provider.fetch(ProviderRequest(provider_key="shop", external_id="a1")))
    assert "sku" not in str(exc.value)


def test_http_provider_invalid_json_raises_schema_error() -> None:
    provider = make_provider(lambda r: httpx.Response(200, content=b"<html>"))
    with pytest.raises(ProviderSchemaError):
        run(provider.fetch(ProviderRequest(provider_key="shop", external_id="a1")))


def test_http_provider_oversized_response_is_rejected() -> None:
    provider = make_provider(
        lambda r: httpx.Response(200, content=b'{"price": "1.00", "pad": "' + b"a" * 500 + b'"}'),
        max_response_bytes=100,
    )
    with pytest.raises(ProviderSchemaError):
        run(provider.fetch(ProviderRequest(provider_key="shop", external_id="a1")))


def test_http_provider_sends_api_key_but_not_in_errors() -> None:
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:  # noqa: ARG001
        seen.append(request.headers.get("authorization"))
        return httpx.Response(500)

    provider = JsonProvider(
        ProviderConfig(key="shop", allowed_hosts=frozenset({"api.shop.example"})),
        "https://api.shop.example",
        api_key="secret-token",
        transport=httpx.MockTransport(handler),
        resolver=_public_resolver,
        limiter=SlidingWindowLimiter(100, 1),
    )
    with pytest.raises(ProviderUnavailableError) as exc:
        run(provider.fetch(ProviderRequest(provider_key="shop", external_id="a1")))
    assert seen == ["Bearer secret-token"] * 3  # 5xx 可重试，默认 3 次
    assert "secret-token" not in str(exc.value)


# ---------------------------------------------------------------- 限流


def test_limiter_waits_when_window_full() -> None:
    slept: list[float] = []
    now = [0.0]
    limiter = SlidingWindowLimiter(
        2, 1.0, clock=lambda: now[0], sleep=_sleep_recorder(slept, now, 0.5)
    )

    async def scenario() -> None:
        await limiter.acquire()
        await limiter.acquire()  # 填满窗口
        await limiter.acquire()  # 必须等待

    run(scenario())
    assert slept and slept[0] > 0


def _sleep_recorder(
    slept: list[float], now: list[float], step: float
):
    async def _sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += max(seconds, step)

    return _sleep


def test_each_provider_has_independent_limiter() -> None:
    a = make_provider(_static({"price": "1.00"}), key="a")
    b = make_provider(_static({"price": "2.00"}), key="b")
    assert a._limiter is not b._limiter  # noqa: SLF001 - 验证独立限流器
    run(a.fetch(ProviderRequest(provider_key="a", external_id="x1")))
    # b 的窗口不受 a 影响：立即成功且不报错
    obs = run(b.fetch(ProviderRequest(provider_key="b", external_id="x2")))
    assert obs.price == Decimal("2.00")


def test_limiter_is_bounded_by_config() -> None:
    limiter = SlidingWindowLimiter(3, 2.0)
    start = time.monotonic()
    run(_acquire_many(limiter, 3))
    assert time.monotonic() - start < 1.0


async def _acquire_many(limiter: SlidingWindowLimiter, count: int) -> None:
    for _ in range(count):
        await limiter.acquire()


# ---------------------------------------------------------------- 静态边界


def test_business_layer_does_not_import_http_provider() -> None:
    """业务快照层不得依赖具体平台/HTTP 实现，保证 Provider 可替换。"""
    banned = {"provider_http", "httpx"}
    for name in ("snapshot_service.py", "snapshot_schemas.py", "import_service.py"):
        source = (AUTHOR / name).read_text(encoding="utf-8")
        tree = ast.parse(source)
        modules: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules.add(node.module)
        hits = {m for m in modules if m.rsplit(".", 1)[-1] in banned}
        assert not hits, f"{name} 依赖了 HTTP 实现: {hits}"


def test_provider_module_does_not_import_api_layer() -> None:
    for name in ("provider.py", "provider_http.py", "provider_schemas.py"):
        tree = ast.parse((AUTHOR / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("app.api")


class ListProvider(HttpProvider):
    """用于验证空结果与非法字段的来源适配。"""

    def parse(self, payload: Any, request: ProviderRequest) -> ProviderObservation:
        if payload is None or payload == []:
            return ProviderObservation(
                status=SnapshotStatus.missing, observed_at=OBSERVED, currency="CNY"
            )
        return ok_observation(**payload)


def test_empty_result_maps_to_missing() -> None:
    provider = ListProvider(
        ProviderConfig(key="shop", allowed_hosts=frozenset({"api.shop.example"})),
        "https://api.shop.example",
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=[])),
        resolver=_public_resolver,
        limiter=SlidingWindowLimiter(100, 1),
    )
    obs = run(provider.fetch(ProviderRequest(provider_key="shop", external_id="a1")))
    assert obs.status is SnapshotStatus.missing
    assert obs.price is None


def test_invalid_source_field_becomes_schema_error() -> None:
    # list_price 低于 price：来源数据非法，应转为 ProviderSchemaError 而非 pydantic 异常

    class BadList(HttpProvider):
        def parse(self, payload: Any, request: ProviderRequest) -> ProviderObservation:
            return ok_observation(
                price=Decimal(str(payload["price"])),
                list_price=Decimal(str(payload["list_price"])),
            )

    bad = BadList(
        ProviderConfig(key="shop", allowed_hosts=frozenset({"api.shop.example"})),
        "https://api.shop.example",
        transport=httpx.MockTransport(_static({"price": "10.00", "list_price": "5.00"})),
        resolver=_public_resolver,
        limiter=SlidingWindowLimiter(100, 1),
    )
    with pytest.raises(ProviderSchemaError) as exc:
        run(bad.fetch(ProviderRequest(provider_key="shop", external_id="a1")))
    assert "5.00" not in str(exc.value)


def test_provider_rejects_key_mismatch() -> None:
    provider = make_provider(_static({"price": "1.00"}))
    with pytest.raises(ProviderUnsupportedError):
        run(provider.fetch(ProviderRequest(provider_key="other", external_id="a1")))


def test_observation_rejects_list_price_lower_than_price() -> None:
    with pytest.raises(ValidationError):
        ok_observation(price=Decimal("10.00"), list_price=Decimal("5.00"))


def test_provider_has_no_database_access() -> None:
    """Provider 不持有会话、不写库：协议层只做读取与标准化。"""
    for name in ("provider.py", "provider_http.py", "provider_schemas.py"):
        source = (AUTHOR / name).read_text(encoding="utf-8")
        for banned in ("sqlmodel", "Session(", "models_ecommerce import (", "crud"):
            assert banned not in source, f"{name} 出现数据库依赖: {banned}"


def test_rate_limited_error_exposes_retry_after_to_shared_retry() -> None:
    """429 的 Retry-After 应被共享重试器识别，退避仍受 max_delay 上限约束。"""
    exc = ProviderRateLimitedError("slow down", retry_after=7.0)
    assert exc.retry_after == 7.0
    assert get_retry_after_seconds(exc) == 7.0
    assert get_retry_after_seconds(ProviderRateLimitedError("x")) is None


def _own_limiter_provider(
    handler: Any, limiter: SlidingWindowLimiter, **kwargs: Any
) -> JsonProvider:
    return JsonProvider(
        ProviderConfig(key="shop", allowed_hosts=frozenset({"api.shop.example"}), **kwargs),
        "https://api.shop.example",
        transport=httpx.MockTransport(handler),
        resolver=_public_resolver,
        limiter=limiter,
    )


def test_limiter_queue_timeout_raises_rate_limited() -> None:
    limiter = SlidingWindowLimiter(1, 100.0)
    run(limiter.acquire())
    with pytest.raises(ProviderRateLimitedError):
        run(limiter.acquire(timeout=0.01))


def test_throttled_source_returns_rate_limited_not_timeout() -> None:
    """排队预算耗尽时应得 rate_limited；超时只用于网络阶段。"""
    provider = _own_limiter_provider(
        _static({"price": "1.00"}),
        SlidingWindowLimiter(1, 100.0),
        timeout_seconds=0.5,
        queue_timeout_seconds=0.05,
        max_attempts=1,
        retry_max_delay_seconds=0.01,
    )
    req = ProviderRequest(provider_key="shop", external_id="a1")
    run(provider.fetch(req))  # 用掉唯一配额
    start = time.monotonic()
    with pytest.raises(ProviderRateLimitedError):
        run(provider.fetch(req))
    assert time.monotonic() - start < 2.0


def test_queue_wait_does_not_consume_attempt_timeout() -> None:
    """排队等待不计入单次尝试的超时预算，因此不会误判为 source timed out。"""
    provider = _own_limiter_provider(
        _static({"price": "1.00"}),
        SlidingWindowLimiter(1, 0.2),
        timeout_seconds=0.05,
        queue_timeout_seconds=2.0,
        max_attempts=1,
    )
    req = ProviderRequest(provider_key="shop", external_id="a1")
    run(provider.fetch(req))
    obs = run(provider.fetch(req))  # 需要排队 ~0.2s，超过 0.05 的尝试超时
    assert obs.price == Decimal("1.00")


def test_total_deadline_covers_queue_attempts_and_backoff() -> None:
    config = ProviderConfig(
        key="shop",
        timeout_seconds=2.0,
        max_attempts=3,
        queue_timeout_seconds=5.0,
        retry_max_delay_seconds=4.0,
    )
    # 5 + 3*2 + 2*4 + 1
    assert config.total_deadline_seconds() == 20.0
