"""受控 HTTP Provider 基类（EC-024）：SSRF 防护、域名 allowlist、TLS、限流、超时、重试。

- 目标 URL 只由配置的 base_url + 固定路径模板 + 校验过的 external_id 拼成，调用方不能传 URL；
- 仅 https、host 必须在 allowlist、不得含 userinfo；DNS 解析结果必须全是公网地址；
- 禁止重定向（避免跳转到内网/非 allowlist 域）；TLS 校验强制开启；
- 响应体大小有上限；错误信息不含响应体与密钥；
- 已知限制：解析后校验与实际连接之间存在 DNS rebinding 窗口，
  以"禁止重定向 + allowlist 域名"缓解；更严格需自定义 transport 固定 IP。
  
  ✅ 不允许调用方传入任意 URL，URL 由模板 + 受控 id 生成
  ✅ 域名白名单，base_url 强校验
  ✅ 强制 HTTPS，禁止 userinfo、自定义端口、IP host
  ✅ 禁止 HTTP 重定向跳转
  ✅ TLS verify 开启，不信任环境代理
  ✅ DNS 解析结果全部校验为公网 IP
  ✅ 响应大小上限，防止炸弹响应
  ✅ 错误信息脱敏，不泄露原始响应内容
  ✅ 限流 + 队列超时
  ✅ 整体请求超时
  ✅ 可重试策略可控
  ✅ 抽象隔离，统一收口外部依赖
"""

import asyncio
import ipaddress
import json
import socket
import time
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from pydantic import ValidationError

from app.domains.competitors.provider import ProviderConfig
from app.domains.competitors.provider_schemas import (
    ProviderBlockedError,
    ProviderError,
    ProviderObservation,
    ProviderRateLimitedError,
    ProviderRequest,
    ProviderSchemaError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    ProviderUnsupportedError,
)
from app.services.retry_service import retry_async

Resolver = Callable[[str], Awaitable[list[str]]]


async def default_resolver(host: str) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


def is_public_ip(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value.split("%")[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def validate_base_url(base_url: str, allowed_hosts: frozenset[str]) -> str:
    """校验配置的 base_url；非法直接拒绝。返回规范化 host。"""
    parts = urlsplit(base_url)
    if parts.scheme != "https":
        raise ProviderBlockedError("only https is allowed")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise ProviderBlockedError("userinfo is not allowed")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise ProviderBlockedError("host required")
    if parts.port not in (None, 443):
        raise ProviderBlockedError("port not allowed")
    if parts.query or parts.fragment:
        raise ProviderBlockedError("query/fragment not allowed in base_url")
    # IP 字面量一律拒绝，必须用 allowlist 内的域名
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ProviderBlockedError("ip literal host not allowed")
    # 单标签名与内网后缀不是公网域名，避免 allowlist 误配放行 localhost
    if "." not in host or host.endswith((".local", ".internal", ".localhost", ".home.arpa")):
        raise ProviderBlockedError("host is not a public DNS name")
    if host not in {h.lower() for h in allowed_hosts}:
        raise ProviderBlockedError("host not in allowlist")
    return host


class SlidingWindowLimiter:
    """每来源独立的进程内限流（多进程下不精确）。"""

    def __init__(
        self,
        limit: int,
        period: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._limit = limit
        self._period = period
        self._clock = clock
        self._sleep = sleep
        self._events: deque[float] = deque()
        self._lock = asyncio.Lock()

    async def acquire(self, timeout: float | None = None) -> None:
        """取一个请求配额；timeout 为排队预算，超出即抛 rate_limited 而不是继续等。"""
        async with self._lock:
            deadline = None if timeout is None else self._clock() + timeout
            while True:
                now = self._clock()
                while self._events and now - self._events[0] >= self._period:
                    self._events.popleft()
                if len(self._events) < self._limit:
                    self._events.append(now)
                    return
                wait = self._period - (now - self._events[0])
                if deadline is not None:
                    remaining = deadline - now
                    if remaining <= 0:
                        raise ProviderRateLimitedError("local rate limit queue timeout")
                    wait = min(wait, remaining)
                await self._sleep(wait)


class HttpProvider(ABC):
    """子类只需提供路径模板与响应解析；网络安全由基类统一负责。"""

    # 固定路径模板，只允许 {external_id} 占位
    path_template: str = "/{external_id}"

    def __init__(
        self,
        config: ProviderConfig,
        base_url: str,
        *,
        api_key: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        resolver: Resolver = default_resolver,
        limiter: SlidingWindowLimiter | None = None,
    ) -> None:
        self._config = config
        self._host = validate_base_url(base_url, config.allowed_hosts)
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._transport = transport
        self._resolver = resolver
        self._limiter = limiter or SlidingWindowLimiter(
            config.rate_limit, config.rate_period_seconds
        )

    @property
    def config(self) -> ProviderConfig:
        return self._config

    @abstractmethod
    def parse(
        self, payload: Any, request: ProviderRequest
    ) -> ProviderObservation:
        """把来源 JSON 解析为标准 DTO；结构非法抛 ProviderSchemaError。"""

    def build_url(self, request: ProviderRequest) -> str:
        # external_id 已被白名单校验，再次 quote 作为纵深防御
        path = self.path_template.format(external_id=quote(request.external_id, safe=""))
        return f"{self._base_url}{path}"

    async def _check_dns(self) -> None:
        try:
            addrs = await self._resolver(self._host)
        except OSError:
            raise ProviderUnavailableError("dns resolution failed") from None
        if not addrs or not all(is_public_ip(a) for a in addrs):
            raise ProviderBlockedError("resolved address is not public")

    def request_options(self, request: ProviderRequest) -> tuple[str, dict[str, Any]]:
        """返回 HTTP 方法和请求参数；默认 GET，签名来源可改用 POST 表单。

        子类只构造接口参数，目标 URL、DNS 公网检查及重定向策略仍由基类控制。
        每次网络尝试都会调用本方法，确保重试时重新生成时间戳和签名。
        """
        return "GET", {}

    async def _request_once(self, request: ProviderRequest) -> ProviderObservation:
        url = self.build_url(request)
        # 构造后再次确认 host 未被篡改
        if (urlsplit(url).hostname or "").lower() != self._host:
            raise ProviderBlockedError("url host mismatch")
        # 限流排队在单次尝试的超时之外，用独立排队预算；超出返回 rate_limited
        await self._limiter.acquire(timeout=self._config.queue_timeout_seconds)
        try:
            async with asyncio.timeout(self._config.timeout_seconds):
                await self._check_dns()
                headers = {"Accept": "application/json"}
                if self._api_key:
                    headers["Authorization"] = f"Bearer {self._api_key}"
                async with httpx.AsyncClient(
                    transport=self._transport,
                    timeout=httpx.Timeout(self._config.timeout_seconds),
                    follow_redirects=False,
                    verify=True,
                    trust_env=False,
                ) as client:
                    method, options = self.request_options(request)
                    async with client.stream(method, url, headers=headers, **options) as resp:
                        if 300 <= resp.status_code < 400:
                            raise ProviderBlockedError("redirect not allowed")
                        if resp.status_code == 429:
                            raise ProviderRateLimitedError(
                                "source rate limited",
                                retry_after=_parse_retry_after(
                                    resp.headers.get("retry-after")
                                ),
                            )
                        if resp.status_code == 404:
                            return self._parse_safe(None, request)
                        if resp.status_code >= 500:
                            raise ProviderUnavailableError(
                                f"source error {resp.status_code}"
                            )
                        if resp.status_code != 200:
                            raise ProviderSchemaError(
                                f"unexpected status {resp.status_code}"
                            )
                        body = bytearray()
                        async for chunk in resp.aiter_bytes():
                            body.extend(chunk)
                            if len(body) > self._config.max_response_bytes:
                                raise ProviderSchemaError("response too large")
        except TimeoutError:
            raise ProviderTimeoutError("source timed out") from None
        except httpx.TimeoutException:
            raise ProviderTimeoutError("source timed out") from None
        except httpx.HTTPError:
            raise ProviderUnavailableError("source unreachable") from None
        try:
            payload = json.loads(bytes(body))
        except ValueError:
            raise ProviderSchemaError("invalid json") from None
        return self._parse_safe(payload, request)

    def _parse_safe(
        self, payload: Any, request: ProviderRequest
    ) -> ProviderObservation:
        """解析失败统一转为 ProviderSchemaError，不向上抛 pydantic 原始异常。"""
        try:
            return self.parse(payload, request)
        except ProviderError:
            raise
        except ValidationError as exc:
            # 只报告字段名与错误类型，不回显来源原始值
            fields = ",".join(str(e["loc"][0]) for e in exc.errors() if e["loc"])
            raise ProviderSchemaError(f"invalid field(s): {fields}") from None

    async def fetch(self, request: ProviderRequest) -> ProviderObservation:
        if request.provider_key != self._config.key:
            raise ProviderUnsupportedError("provider key mismatch")

        async def op() -> ProviderObservation:
            return await self._request_once(request)

        def retry_if(exc: Exception) -> bool:
            return isinstance(exc, ProviderError) and exc.retryable

        return await retry_async(
            op,
            max_attempts=self._config.max_attempts,
            max_delay=self._config.retry_max_delay_seconds,
            retry_if=retry_if,
        )


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None
