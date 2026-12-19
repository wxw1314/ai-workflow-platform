"""按监控目标采集；网络请求前关闭会话，写入前重新检查归属及状态。"""

import asyncio
import uuid
from functools import lru_cache

from app.domains.competitors import collection_run_service as runs
from app.domains.competitors.provider import (
    ProviderRegistry,
    fetch_observation,
    to_snapshot_write,
)
from app.domains.competitors.provider_schemas import (
    ProviderBlockedError,
    ProviderError,
    ProviderRequest,
)
from app.domains.competitors.service import get_competitor, get_competitor_product
from app.domains.competitors.snapshot_service import record_snapshot
from app.models_ecommerce import CompetitorStatus, Platform, SnapshotStatus


@lru_cache(maxsize=1)
def configured_registry() -> ProviderRegistry | None:
    """按进程缓存来源注册表及限流器；变更配置后需要重启服务。"""
    from app.core.config import settings
    from app.domains.competitors.taobao_provider import TaobaoProvider

    if not settings.TAOBAO_COLLECTION_ENABLED:
        # 关闭外部采集时，调度器仍可按原有流程分析数据库中的快照。
        return None
    if not settings.TAOBAO_APP_KEY or not settings.TAOBAO_APP_SECRET:
        # 已启用却缺少必要凭据时明确失败，避免被误认为完成了一次实时采集。
        raise ProviderBlockedError("taobao credentials not configured")
    registry = ProviderRegistry()
    registry.register(
        TaobaoProvider(
            app_key=settings.TAOBAO_APP_KEY.get_secret_value(),
            app_secret=settings.TAOBAO_APP_SECRET.get_secret_value(),
            session=settings.TAOBAO_SESSION.get_secret_value()
            if settings.TAOBAO_SESSION
            else None,
        )
    )
    return registry


async def collect_price(
    *,
    session_factory,
    owner_id: uuid.UUID,
    competitor_product_id: uuid.UUID,
    registry: ProviderRegistry | None = None,
) -> str | None:
    """采集一个监控目标；返回写入摘要，未启用或不支持的平台返回 None。

    owner_id 由后台任务的持久化记录提供；读取和写入均重新检查对象归属。
    registry 可由测试注入，生产调用默认使用服务端配置的注册表。
    """
    registry = registry if registry is not None else configured_registry()
    if registry is None:
        return None
    # 第一段短会话：确认采集对象及来源，建立持久化批次后释放数据库连接。
    with session_factory() as session:
        item = get_competitor_product(
            session=session,
            owner_id=owner_id,
            competitor_product_id=competitor_product_id,
        )
        competitor = get_competitor(
            session=session, owner_id=owner_id, competitor_id=item.competitor_id
        )
        if competitor.platform not in (Platform.taobao, Platform.tmall):
            return None
        if (
            item.status != CompetitorStatus.active
            or competitor.status != CompetitorStatus.active
        ):
            raise ProviderBlockedError("collection target is archived")
        external_id = item.external_id
        request = ProviderRequest(provider_key="taobao_top", external_id=external_id)
        batch_id = runs.create_run(session=session, owner_id=owner_id).id

    try:
        # 此时上面的会话已关闭；限流排队、网络等待及重试都不占用数据库事务。
        observation = await fetch_observation(registry, request)
        if observation.status != SnapshotStatus.ok:
            # 无有效价格时停止本轮分析，避免把旧快照当成刚采集到的结果。
            raise ProviderBlockedError("collection returned no usable price")
        with session_factory() as session:
            # 网络等待期间商品可能归档、换绑或变更归属，落库前必须重新读取校验。
            item = get_competitor_product(
                session=session,
                owner_id=owner_id,
                competitor_product_id=competitor_product_id,
            )
            competitor = get_competitor(
                session=session, owner_id=owner_id, competitor_id=item.competitor_id
            )
            if (
                item.external_id != external_id
                or item.status != CompetitorStatus.active
                or competitor.status != CompetitorStatus.active
                or competitor.platform not in (Platform.taobao, Platform.tmall)
            ):
                raise ProviderBlockedError("collection target changed")
            data = to_snapshot_write(observation).model_copy(
                update={"collection_run_id": batch_id}
            )
            result = record_snapshot(
                session=session,
                owner_id=owner_id,
                competitor_product_id=competitor_product_id,
                data=data,
            )
            # record_snapshot 复用已有幂等键，重复结果不会覆盖已有历史记录。
            runs.finish_run(
                session=session,
                owner_id=owner_id,
                run_id=batch_id,
                item_total=1,
                item_ok=1,
                item_failed=0,
            )
            return f"taobao collection: {result.outcome}"
    except (Exception, asyncio.CancelledError) as exc:
        # 原写入会话可能已回滚；使用独立会话记录失败，摘要只保留受控错误类别。
        # 任务取消也需结束批次，随后重新抛出，让调度器继续处理取消信号。
        with session_factory() as session:
            runs.finish_run(
                session=session,
                owner_id=owner_id,
                run_id=batch_id,
                item_total=1,
                item_ok=0,
                item_failed=1,
                error_summary=exc.code
                if isinstance(exc, ProviderError)
                else "collection_failed",
            )
        raise
