"""启动方式：在 backend 目录运行 python -m app.workers.monitoring。"""

import asyncio
import logging
import signal
from contextlib import contextmanager

from sqlalchemy import Engine, text
from sqlmodel import Session

# 先加载主模型，遵守当前仓库的分文件模型初始化顺序。
import app.models  # noqa: F401
from app.domains.monitoring.scheduler import run_forever

logger = logging.getLogger(__name__)
# 固定命名空间内的锁标识，同一数据库只允许一个监控进程持有。
MONITORING_LOCK_ID = 59440301


@contextmanager
def exclusive_worker(engine: Engine):
    """用专用数据库连接持有会话级锁；普通连接池会话不能代替这条连接。"""
    # AUTOCOMMIT 避免为了持有锁而长期开启数据库事务。
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        acquired = connection.execute(
            text("SELECT pg_try_advisory_lock(:key)"), {"key": MONITORING_LOCK_ID}
        ).scalar_one()
        if not acquired:
            raise RuntimeError(
                "another monitoring worker already owns the database lock"
            )
        backend_pid = connection.execute(text("SELECT pg_backend_pid()")).scalar_one()

        def check_leader():
            # 禁止 SQLAlchemy 在连接失效后透明重连：新连接不再持有原来的会话锁。
            if connection.closed or connection.invalidated:
                raise RuntimeError("monitoring worker lock connection lost")
            if (
                connection.execute(text("SELECT pg_backend_pid()")).scalar_one()
                != backend_pid
            ):
                raise RuntimeError("monitoring worker lock connection changed")

        try:
            yield check_leader
        finally:
            # 失效连接由 PostgreSQL 自动释放锁；不能在新连接上尝试解锁。
            if not connection.closed and not connection.invalidated:
                connection.execute(
                    text("SELECT pg_advisory_unlock(:key)"), {"key": MONITORING_LOCK_ID}
                )


async def main():
    # 不导入 app.main，避免初始化 HTTP、Checkpointer、LLM 等无关服务。
    from app.core.db import async_engine, engine

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop_event.set)

    try:
        with exclusive_worker(engine) as check_leader:
            logger.info("monitoring worker started")
            await run_forever(
                lambda: Session(engine),
                stop_event=stop_event,
                check_leader=check_leader,
            )
    finally:
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.remove_signal_handler(sig)
        engine.dispose()
        await async_engine.dispose()
        logger.info("monitoring worker stopped")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    try:
        asyncio.run(main())
    except Exception:
        # 不输出数据库连接串、配置值或第三方异常原文。
        logger.error(
            "monitoring worker failed; check database availability and singleton deployment"
        )
        raise SystemExit(1) from None
