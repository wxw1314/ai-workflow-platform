import asyncio
import logging
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from uuid import UUID

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    PermissionDeniedError,
    RateLimitError,
)
from sqlmodel import Session, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models import Document, DocumentChunk, KnowledgeBase
from app.services.embedding_service import qwen_embeddings
from app.services.retry_service import (
    is_retryable_database_error,
    retry_async,
    retry_sync,
)
from app.services.vector_store_service import milvus_vector_store

logger = logging.getLogger(__name__)
RetryCallback = Callable[[int, Exception, float, str], None]


class RetrievalServiceError(Exception):
    def __init__(
        self, code: str, message: str, *, retryable: bool = False
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


def _notify_retry(
    callback: RetryCallback | None, service: str
) -> Callable[[int, Exception, float], None] | None:
    if callback is None:
        return None

    def notify(attempt: int, exc: Exception, delay: float) -> None:
        callback(attempt, exc, delay, service)

    return notify


def _classify_embedding_error(exc: Exception) -> RetrievalServiceError:
    if isinstance(exc, (AuthenticationError, PermissionDeniedError)):
        return RetrievalServiceError(
            "EMBEDDING_AUTH_ERROR", "Embedding 服务认证或权限配置异常。"
        )
    if isinstance(exc, RateLimitError):
        return RetrievalServiceError(
            "EMBEDDING_RATE_LIMITED",
            "Embedding 服务当前请求过多，请稍后再试。",
            retryable=True,
        )
    if isinstance(exc, (APIConnectionError, APITimeoutError)):
        return RetrievalServiceError(
            "EMBEDDING_CONNECTION_ERROR",
            "Embedding 服务暂时无法连接。",
            retryable=True,
        )
    if isinstance(exc, BadRequestError):
        return RetrievalServiceError(
            "EMBEDDING_BAD_REQUEST", "Embedding 请求参数不正确。"
        )
    if isinstance(exc, APIStatusError):
        if exc.status_code >= 500:
            return RetrievalServiceError(
                "EMBEDDING_SERVER_ERROR",
                "Embedding 服务暂时不可用。",
                retryable=True,
            )
        return RetrievalServiceError(
            "EMBEDDING_API_ERROR", "Embedding 服务请求失败。"
        )
    return RetrievalServiceError("EMBEDDING_ERROR", "Embedding 处理失败。")


def _chunk_rows_statement(
    *,
    chunk_ids: Sequence[UUID],
    knowledge_base_ids: Sequence[UUID],
):
    """构造带文档来源与片段定位的 Chunk 查询。

    同时关联 KnowledgeBase，让调用方拿到分类；租户边界由
    knowledge_base_ids 限定，向量库里的脏数据不会越权返回。
    """
    return (
        select(
            DocumentChunk.id,
            DocumentChunk.document_id,
            DocumentChunk.content,
            DocumentChunk.character_count,
            DocumentChunk.chunk_index,
            Document.filename,
            Document.version,
            Document.effective_until,
            KnowledgeBase.category,
        )
        .join(Document, Document.id == DocumentChunk.document_id)
        .join(KnowledgeBase, KnowledgeBase.id == Document.knowledge_base_id)
        .where(
            DocumentChunk.id.in_(list(chunk_ids)),
            Document.knowledge_base_id.in_(list(knowledge_base_ids)),
        )
    )


def _is_expired(effective_until: datetime | None, now: datetime) -> bool:
    """判断文档是否已过有效期；未填写有效期视为长期有效。"""
    if effective_until is None:
        return False
    if effective_until.tzinfo is None:
        effective_until = effective_until.replace(tzinfo=UTC)
    return effective_until < now


def _assemble_chunks(rows, scores: dict[str, float]) -> list[dict]:
    """把数据库行与向量分数合并为统一检索结果，按相关度降序。

    结果只包含同时存在于 Milvus 与 PostgreSQL、且属于已授权知识库的片段，
    因此 Milvus 中残留的孤儿向量或跨租户 chunk_id 会被静默丢弃。
    """
    now = datetime.now(UTC)
    items: list[dict] = []

    for row in rows:
        chunk_id = str(row.id)
        score = scores.get(chunk_id)
        if score is None:
            continue

        effective_until = row.effective_until
        category = row.category
        items.append(
            {
                "chunk_id": chunk_id,
                "document_id": str(row.document_id),
                "filename": row.filename,
                "chunk_index": row.chunk_index,
                "content": row.content,
                "character_count": row.character_count,
                "category": (
                    category.value if hasattr(category, "value") else category
                ),
                "version": row.version,
                "effective_until": (
                    effective_until.isoformat() if effective_until else None
                ),
                "is_expired": _is_expired(effective_until, now),
                "score": score,
            }
        )

    items.sort(key=lambda item: item["score"], reverse=True)
    return items


async def retrieve_chunks(
    *,
    session: AsyncSession,
    query: str,
    knowledge_base_id: UUID,
    limit: int = 5,
    on_retry: RetryCallback | None = None,
) -> list[dict]:
    if not query.strip():
        raise ValueError("Query cannot be empty")
    if limit < 1:
        raise ValueError("Limit must be greater than 0")

    # 1. Embedding：SDK max_retries 应设为 0，由应用层统一控制。
    try:
        query_embedding = await retry_async(
            lambda: qwen_embeddings.aembed_query(query),
            max_attempts=3,
            base_delay=1.0,
            max_delay=8.0,
            on_retry=_notify_retry(on_retry, "embedding"),
        )
    except Exception as exc:
        logger.exception("Embedding request failed")
        raise _classify_embedding_error(exc) from exc

    # 2. Milvus：同步 SDK 放入工作线程，避免阻塞事件循环。
    try:
        search_results = await asyncio.to_thread(
            retry_async_milvus_search,
            query_embedding,
            str(knowledge_base_id),
            limit,
            on_retry,
        )
    except Exception as exc:
        logger.exception("Milvus search failed")
        raise RetrievalServiceError(
            "VECTOR_SEARCH_UNAVAILABLE",
            "Milvus 向量检索服务暂时不可用，或检索配置存在问题。",
            retryable=True,
        ) from exc

    if not search_results:
        return []

    # 同一 chunk 可能被重复命中，保留最高分即可
    scores: dict[str, float] = {}
    for item in search_results:
        chunk_id = str(item["chunk_id"])
        scores[chunk_id] = max(scores.get(chunk_id, 0.0), float(item["score"]))

    statement = _chunk_rows_statement(
        chunk_ids=[UUID(chunk_id) for chunk_id in scores],
        knowledge_base_ids=[knowledge_base_id],
    )

    # 3. PostgreSQL：仅对明确的连接中断、08xxx、序列化失败和死锁重试。
    async def query_postgres():
        try:
            result = await session.exec(statement)
            return result.all()
        except Exception:
            # 失败事务必须 rollback，才能尝试下一次。
            await session.rollback()
            raise

    try:
        db_chunks = await retry_async(
            query_postgres,
            max_attempts=3,
            base_delay=0.5,
            max_delay=4.0,
            on_retry=_notify_retry(on_retry, "postgresql"),
            retry_if=is_retryable_database_error,
        )
    except Exception as exc:
        await session.rollback()
        if is_retryable_database_error(exc):
            logger.exception("PostgreSQL retrieval unavailable after retries")
            raise RetrievalServiceError(
                "DATABASE_UNAVAILABLE",
                "PostgreSQL 数据库连接暂时不可用，检索未能完成。",
                retryable=True,
            ) from exc
        logger.exception("PostgreSQL retrieval query failed")
        raise

    return _assemble_chunks(db_chunks, scores)


def retrieve_chunks_sync(
    *,
    session: Session,
    query: str,
    knowledge_base_ids: Sequence[UUID],
    limit: int = 5,
    on_retry: RetryCallback | None = None,
) -> list[dict]:
    """同步版多知识库检索，供只用同步 Session 的 Agent 工具复用。

    与异步版共享同一套结果组装逻辑，区别只是用同步 SDK 调用 Embedding
    和 Milvus；异常统一转换为 RetrievalServiceError，便于上层区分
    "检索服务失败"和"检索成功但没有命中"。
    """
    if not query.strip():
        raise ValueError("Query cannot be empty")
    if limit < 1:
        raise ValueError("Limit must be greater than 0")
    if not knowledge_base_ids:
        return []

    # 1. 只对查询做一次 Embedding，多个知识库共用同一向量
    try:
        query_embedding = retry_sync(
            lambda: qwen_embeddings.embed_query(query),
            max_attempts=3,
            base_delay=1.0,
            max_delay=8.0,
            on_retry=_notify_retry(on_retry, "embedding"),
        )
    except Exception as exc:
        logger.exception("Embedding request failed")
        raise _classify_embedding_error(exc) from exc

    # 2. 逐个知识库检索向量；单个知识库故障不应掩盖其余知识库的结果
    scores: dict[str, float] = {}
    for knowledge_base_id in knowledge_base_ids:
        try:
            hits = retry_sync(
                lambda kb_id=str(knowledge_base_id): milvus_vector_store.search(
                    query_embedding=query_embedding,
                    knowledge_base_id=kb_id,
                    limit=limit,
                ),
                max_attempts=3,
                base_delay=0.5,
                max_delay=4.0,
                on_retry=_notify_retry(on_retry, "milvus"),
            )
        except Exception as exc:
            logger.exception("Milvus search failed")
            raise RetrievalServiceError(
                "VECTOR_SEARCH_UNAVAILABLE",
                "Milvus 向量检索服务暂时不可用，或检索配置存在问题。",
                retryable=True,
            ) from exc

        for hit in hits:
            chunk_id = str(hit["chunk_id"])
            scores[chunk_id] = max(scores.get(chunk_id, 0.0), float(hit["score"]))

    if not scores:
        return []

    # 3. 回查 PostgreSQL 并补齐文档来源、片段定位和版本信息
    statement = _chunk_rows_statement(
        chunk_ids=[UUID(chunk_id) for chunk_id in scores],
        knowledge_base_ids=list(knowledge_base_ids),
    )

    try:
        rows = session.exec(statement).all()
    except Exception as exc:
        session.rollback()
        if is_retryable_database_error(exc):
            logger.exception("PostgreSQL retrieval unavailable")
            raise RetrievalServiceError(
                "DATABASE_UNAVAILABLE",
                "PostgreSQL 数据库连接暂时不可用，检索未能完成。",
                retryable=True,
            ) from exc
        raise

    return _assemble_chunks(rows, scores)[:limit]


def retry_async_milvus_search(
    query_embedding: list[float],
    knowledge_base_id: str,
    limit: int,
    on_retry: RetryCallback | None = None,
) -> list[dict]:
    return retry_sync(
        lambda: milvus_vector_store.search(
            query_embedding=query_embedding,
            knowledge_base_id=knowledge_base_id,
            limit=limit,
        ),
        max_attempts=3,
        base_delay=0.5,
        max_delay=4.0,
        on_retry=_notify_retry(on_retry, "milvus"),
    )
