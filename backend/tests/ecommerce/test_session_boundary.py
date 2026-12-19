"""EC-004-C 同步/异步会话边界验证：短生命周期同步 Session + asyncio.to_thread。

验证 ADR-004 的跨边界机制在真实引擎上可用：
- 线程内独立创建同步 Session，不复用请求级 AsyncSession；
- 通过 asyncio.to_thread 执行阻塞查询，结果可返回异步上下文。
不验证延迟/阻塞指标（属业务 EC 实测范围）。
"""

import asyncio
import threading

from sqlalchemy import func
from sqlmodel import Session, select

from app.core.db import engine
from app.models import User


def _count_users_and_capture_thread() -> tuple[int, int]:
    with Session(engine) as session:
        count = session.exec(select(func.count()).select_from(User)).one()
    return count, threading.get_ident()


def test_short_lived_sync_session_via_to_thread() -> None:
    async def run() -> tuple[int, int]:
        return await asyncio.to_thread(_count_users_and_capture_thread)

    count, thread_id = asyncio.run(run())
    assert count >= 1
    assert thread_id != threading.get_ident()


def test_each_to_thread_call_creates_its_own_session() -> None:
    async def run() -> tuple[int, int]:
        first = await asyncio.to_thread(_count_users_and_capture_thread)
        second = await asyncio.to_thread(_count_users_and_capture_thread)
        return first[0], second[0]

    first_count, second_count = asyncio.run(run())
    assert first_count == second_count
