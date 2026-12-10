import logging
import time
import uuid
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

import sentry_sdk
from fastapi import FastAPI, Request
from langfuse import Langfuse, get_client
from sqlmodel import Session
from starlette.middleware.cors import CORSMiddleware

from app.api.main import api_router
from app.core.checkpointer import checkpointer_manager
from app.core.config import settings
from app.core.db import async_engine, engine
from app.domains.monitoring import scheduler as monitoring_scheduler

FRONTEND_DIR = Path(__file__).parent / "frontend"
logger = logging.getLogger(__name__)


def custom_generate_unique_id(route):
    tag = route.tags[0] if route.tags else "default"
    return f"{tag}-{route.name}"


if settings.SENTRY_DSN and settings.FASTAPI_ENV != "development":
    sentry_sdk.init(dsn=str(settings.SENTRY_DSN), enable_tracing=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 初始化 Langfuse
    if settings.LANGFUSE_TRACING_ENABLED:
        Langfuse(
            public_key=settings.LANGFUSE_PUBLIC_KEY,
            secret_key=settings.LANGFUSE_SECRET_KEY,
            base_url=settings.LANGFUSE_BASE_URL,
            tracing_enabled=True,
        )
        app.state.langfuse = get_client()
    else:
        app.state.langfuse = None

    # 初始化 Checkpointer
    await checkpointer_manager.initialize()
    app.state.checkpointer = checkpointer_manager.checkpointer

    # 启动监控调度器
    @contextmanager
    def _session_factory():
        with Session(engine) as s:
            yield s

    await monitoring_scheduler.start(_session_factory)

    try:
        yield
    finally:
        # 停止监控调度器
        await monitoring_scheduler.stop()

        # 关闭 Checkpointer
        await checkpointer_manager.close()

        # 释放 Langfuse 后台资源，并发送剩余 Trace
        if app.state.langfuse is not None:
            app.state.langfuse.shutdown()

        # 释放数据库连接
        await async_engine.dispose()


app = FastAPI(
    title=settings.PROJECT_NAME,
    openapi_url=f"{settings.API_V1_STR}/openapi.json",
    generate_unique_id_function=custom_generate_unique_id,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.FRONTEND_HOST],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def request_logging_middleware(request: Request, call_next):
    """记录请求 ID、方法、路径、状态与耗时。

    不记录请求体、请求头和查询参数，避免泄露 Token 或敏感输入。
    """
    request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
    started = time.perf_counter()

    try:
        response = await call_next(request)
    except Exception:
        duration_ms = (time.perf_counter() - started) * 1000
        logger.exception(
            "request failed request_id=%s method=%s path=%s duration_ms=%.1f",
            request_id,
            request.method,
            request.url.path,
            duration_ms,
        )
        raise

    duration_ms = (time.perf_counter() - started) * 1000
    response.headers["x-request-id"] = request_id
    logger.info(
        "request request_id=%s method=%s path=%s status=%s duration_ms=%.1f",
        request_id,
        request.method,
        request.url.path,
        response.status_code,
        duration_ms,
    )
    return response

app.include_router(api_router, prefix=settings.API_V1_STR)

app.frontend("/", directory=FRONTEND_DIR)
