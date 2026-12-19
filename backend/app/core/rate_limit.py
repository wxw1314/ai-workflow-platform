"""进程内滑动窗口限流。

适用于单进程部署。多 worker / 多实例部署时每个进程独立计数，
如需全局配额应改用 Redis 等共享存储。
"""

import threading
import time
from collections import deque

from fastapi import HTTPException, Request, status

from app.core.config import settings


def client_identity(request: Request) -> str:
    """按客户端 IP 限流；不信任可伪造的 X-Forwarded-For。"""
    return request.client.host if request.client else "unknown"


class SlidingWindowLimiter:
    def __init__(self, max_calls: int, window_seconds: float) -> None:
        self.max_calls = max_calls
        self.window_seconds = window_seconds
        self._events: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def check(self, key: str) -> float | None:
        """通过返回 None；被限流返回建议的 Retry-After 秒数。"""
        now = time.monotonic()
        cutoff = now - self.window_seconds

        with self._lock:
            events = self._events.setdefault(key, deque())

            while events and events[0] < cutoff:
                events.popleft()

            if len(events) >= self.max_calls:
                return max(self.window_seconds - (now - events[0]), 0.0)

            events.append(now)

            # 防止 key 无限增长：过阈值时清理已过期的空队列
            if len(self._events) > 10_000:
                self._events = {
                    item_key: queue
                    for item_key, queue in self._events.items()
                    if queue and queue[-1] >= cutoff
                }

            return None


_limiters: dict[tuple[str, int], SlidingWindowLimiter] = {}
_limiters_lock = threading.Lock()


def _get_limiter(name: str, max_calls_per_minute: int) -> SlidingWindowLimiter:
    key = (name, max_calls_per_minute)
    with _limiters_lock:
        limiter = _limiters.get(key)
        if limiter is None:
            limiter = SlidingWindowLimiter(max_calls_per_minute, 60.0)
            _limiters[key] = limiter
        return limiter


def reset_rate_limiters() -> None:
    """清空限流状态，供测试使用。"""
    with _limiters_lock:
        _limiters.clear()


def _enforce(name: str, max_calls_per_minute: int, key: str) -> None:
    if not settings.RATE_LIMIT_ENABLED:
        return

    limiter = _get_limiter(name, max_calls_per_minute)
    retry_after = limiter.check(key)

    if retry_after is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="请求过于频繁，请稍后再试。",
            headers={"Retry-After": str(int(retry_after) + 1)},
        )


def enforce_login_rate_limit(request: Request) -> None:
    _enforce(
        "login",
        settings.RATE_LIMIT_LOGIN_PER_MINUTE,
        client_identity(request),
    )


def enforce_signup_rate_limit(request: Request) -> None:
    _enforce(
        "signup",
        settings.RATE_LIMIT_SIGNUP_PER_MINUTE,
        client_identity(request),
    )


def enforce_password_recovery_rate_limit(request: Request) -> None:
    _enforce(
        "password-recovery",
        settings.RATE_LIMIT_PASSWORD_RECOVERY_PER_MINUTE,
        client_identity(request),
    )


def enforce_agent_rate_limit(user_id: str) -> None:
    _enforce(
        "agent",
        settings.RATE_LIMIT_AGENT_PER_MINUTE,
        user_id,
    )


def enforce_execution_rate_limit(user_id: str) -> None:
    """EC-042 受控执行限流：按用户，防止重复点击或脚本刷外部平台。"""
    _enforce(
        "approval-execution",
        settings.EXECUTION_RATE_LIMIT_PER_MINUTE,
        user_id,
    )
