"""分析会话创建的分段计时，不记录身份、请求体或数据库参数。"""

import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import Request

from app.core.config import settings

# 复用 Uvicorn 的 INFO 输出，默认启动配置下即可看到诊断，无需打开 SQL 参数日志。
logger = logging.getLogger("uvicorn.error.analysis_conversations")


def is_conversation_creation(request: Request) -> bool:
    return (
        request.method == "POST"
        and request.url.path == f"{settings.API_V1_STR}/agent/analysis/conversations"
    )


@contextmanager
def conversation_stage(request: Request, stage: str) -> Iterator[None]:
    if not is_conversation_creation(request):
        yield
        return
    started = time.perf_counter()
    outcome = "ok"
    try:
        yield
    except BaseException:
        outcome = "error"
        raise
    finally:
        logger.info(
            "conversation_stage request_id=%s stage=%s outcome=%s duration_ms=%.1f",
            getattr(request.state, "request_id", "-"),
            stage,
            outcome,
            (time.perf_counter() - started) * 1000,
        )
