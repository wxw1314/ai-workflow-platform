"""追加近期模拟经营数据，保留已有历史；仅处理指定账号的演示商品。"""

import hashlib
import random
import uuid
from datetime import UTC, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from sqlmodel import Session, select

from app.domains.competitors.snapshot_schemas import SnapshotWrite
from app.models_ecommerce import (
    Competitor,
    CompetitorProduct,
    CompetitorSnapshot,
    CompetitorStatus,
    Order,
    OrderItem,
    OrderStatus,
    Product,
    ProductDailyMetric,
    ProductStatus,
    SnapshotStatus,
    SourceType,
)

CENT = Decimal("0.01")


def _random(seed: int, identity: str, day) -> random.Random:
    # 不依赖 Python 进程随机 hash，同一商品、日期和种子可复现。
    digest = hashlib.sha256(f"{seed}:{identity}:{day}".encode()).digest()
    return random.Random(int.from_bytes(digest, "big"))


def refresh_demo_data(
    *,
    session: Session,
    owner_id: uuid.UUID,
    now: datetime,
    days: int = 30,
    seed: int = 20261216,
    timezone: str = "Asia/Shanghai",
) -> dict:
    """只追加模拟订单、日指标、快照；由调用方统一提交或回滚，不删除历史。"""
    if now.tzinfo is None or now.utcoffset() is None or not 1 <= days <= 90:
        raise ValueError("now 必须带时区，days 必须为 1～90")
    now = now.astimezone(UTC)
    zone = ZoneInfo(timezone)
    today = now.astimezone(zone).date()
    first = today - timedelta(days=days - 1)
    start = datetime.combine(first, time.min, zone).astimezone(UTC)
    products = list(
        session.exec(
            select(Product).where(
                Product.owner_id == owner_id,
                Product.is_demo.is_(True),
                Product.source_type == SourceType.demo,
                Product.status == ProductStatus.active,
            )
        ).all()
    )
    if len(products) > 500:
        raise ValueError("演示商品超过500个，拒绝无界生成")
    stats = {
        "products": len(products),
        "metrics": 0,
        "orders": 0,
        "order_items": 0,
        "units_sold": 0,
        "skipped_days": 0,
        "skipped_no_price": 0,
        "competitor_products": 0,
        "snapshots": 0,
        "date_from": str(first),
        "date_to": str(today),
    }
    ids = [p.id for p in products]
    existing_metrics = (
        set(
            session.exec(
                select(
                    ProductDailyMetric.product_id, ProductDailyMetric.metric_date
                ).where(
                    ProductDailyMetric.owner_id == owner_id,
                    ProductDailyMetric.product_id.in_(ids),
                    ProductDailyMetric.metric_date >= first,
                    ProductDailyMetric.metric_date <= today,
                )
            ).all()
        )
        if ids
        else set()
    )
    # 已有订单的日期也不补随机订单，避免改变旧统计口径或混入真实订单。
    existing_orders = (
        session.exec(
            select(OrderItem.product_id, Order.ordered_at)
            .join(
                Order,
                Order.id == OrderItem.order_id,
            )
            .where(
                Order.owner_id == owner_id,
                OrderItem.owner_id == owner_id,
                OrderItem.product_id.in_(ids),
                Order.ordered_at >= start,
            )
        ).all()
        if ids
        else []
    )
    occupied = existing_metrics | {
        (pid, ts.astimezone(zone).date()) for pid, ts in existing_orders
    }

    for product in products:
        if product.list_price is None or product.list_price <= 0:
            stats["skipped_no_price"] += 1
            continue
        changed = False
        for offset in range(days):
            day = first + timedelta(days=offset)
            if (product.id, day) in occupied:
                stats["skipped_days"] += 1
                continue
            rng = _random(seed, str(product.id), day)
            order_count = rng.randint(3, 9)
            units = 0
            revenue = Decimal("0.00")
            for index in range(order_count):
                quantity = rng.randint(1, 8)
                price = (
                    product.list_price * Decimal(rng.randint(88, 100)) / 100
                ).quantize(CENT, rounding=ROUND_HALF_UP)
                amount = price * quantity
                ordered_at = min(
                    datetime.combine(day, time(9 + index), zone).astimezone(UTC), now
                )
                order = Order(
                    owner_id=owner_id,
                    order_no=f"DRF-{day:%Y%m%d}-{product.id.hex[:16]}-{index}",
                    platform=product.platform,
                    status=OrderStatus.completed,
                    ordered_at=ordered_at,
                    paid_at=min(ordered_at + timedelta(minutes=5), now),
                    currency=product.currency,
                    total_amount=amount,
                    source_type=SourceType.demo,
                    is_demo=True,
                )
                session.add(order)
                session.add(
                    OrderItem(
                        owner_id=owner_id,
                        order_id=order.id,
                        product_id=product.id,
                        quantity=quantity,
                        unit_price=price,
                        line_amount=amount,
                        currency=product.currency,
                        source_type=SourceType.demo,
                        is_demo=True,
                    )
                )
                units += quantity
                revenue += amount
            visits = order_count * rng.randint(15, 55)
            session.add(
                ProductDailyMetric(
                    owner_id=owner_id,
                    product_id=product.id,
                    metric_date=day,
                    visits=visits,
                    orders=order_count,
                    units_sold=units,
                    revenue=revenue,
                    refund_amount=Decimal("0.00"),
                    conversion_rate=(Decimal(order_count) / visits).quantize(
                        Decimal("0.0001")
                    ),
                    currency=product.currency,
                    coverage_note="近期随机演示数据；销量和收入由模拟订单汇总",
                    source_type=SourceType.demo,
                    is_demo=True,
                )
            )
            stats["orders"] += order_count
            stats["order_items"] += order_count
            stats["metrics"] += 1
            stats["units_sold"] += units
            changed = True
        if changed:
            product.updated_at = now
            session.add(product)

    competitors = list(
        session.exec(
            select(Competitor).where(
                Competitor.owner_id == owner_id,
                Competitor.is_demo.is_(True),
                Competitor.source_type == SourceType.demo,
                Competitor.status == CompetitorStatus.active,
            )
        ).all()
    )
    parents = {c.id: c for c in competitors}
    items = (
        list(
            session.exec(
                select(CompetitorProduct).where(
                    CompetitorProduct.owner_id == owner_id,
                    CompetitorProduct.is_demo.is_(True),
                    CompetitorProduct.source_type == SourceType.demo,
                    CompetitorProduct.status == CompetitorStatus.active,
                    CompetitorProduct.competitor_id.in_(list(parents)),
                )
            ).all()
        )
        if parents
        else []
    )
    if len(items) > 500:
        raise ValueError("演示竞品商品超过500个，拒绝无界生成")
    stats["competitor_products"] = len(items)
    item_ids = [p.id for p in items]
    # 旧脚本可能漏标 is_demo；以已核对的父商品和 source_type=demo 限定模拟来源。
    historical = (
        list(
            session.exec(
                select(CompetitorSnapshot)
                .where(
                    CompetitorSnapshot.owner_id == owner_id,
                    CompetitorSnapshot.competitor_product_id.in_(item_ids),
                    CompetitorSnapshot.source_type == SourceType.demo,
                )
                .order_by(CompetitorSnapshot.observed_at.desc())
            ).all()
        )
        if item_ids
        else []
    )
    latest = {}
    refs = {(s.competitor_product_id, s.source_ref) for s in historical}
    for snapshot in historical:
        if snapshot.status == SnapshotStatus.ok and snapshot.price is not None:
            latest.setdefault(snapshot.competitor_product_id, snapshot)
    for item in items:
        baseline = latest.get(item.id)
        # 没有历史价格时使用明确的模拟基准，不将模拟值描述为平台事实。
        base_price = baseline.price if baseline else Decimal("99.90")
        currency = (
            baseline.currency
            if baseline
            else (
                "USD"
                if parents[item.competitor_id].platform.value == "shopify"
                else "CNY"
            )
        )
        changed = False
        for offset in range(days):
            day = first + timedelta(days=offset)
            ref = f"demo-refresh:{item.id}:{day}"
            if (item.id, ref) in refs:
                continue
            rng = _random(seed, str(item.id), day)
            price = (base_price * Decimal(rng.randint(92, 108)) / 100).quantize(
                CENT, rounding=ROUND_HALF_UP
            )
            observed = min(datetime.combine(day, time(12), zone).astimezone(UTC), now)
            data = SnapshotWrite(
                observed_at=observed,
                collected_at=observed,
                source_updated_at=observed,
                price=price,
                list_price=(base_price * Decimal("1.25")).quantize(CENT),
                currency=currency,
                rating=Decimal(rng.randint(43, 49)) / 10,
                review_count=(baseline.review_count or 800) + offset * 7
                if baseline
                else 800 + offset * 7,
                source_type=SourceType.demo,
                source_ref=ref,
            )
            session.add(
                CompetitorSnapshot(
                    owner_id=owner_id,
                    competitor_product_id=item.id,
                    is_demo=True,
                    **data.model_dump(exclude={"collection_run_id"}),
                )
            )
            stats["snapshots"] += 1
            changed = True
        if changed:
            item.updated_at = now
            parents[item.competitor_id].updated_at = now
            session.add(item)
            session.add(parents[item.competitor_id])
    session.flush()
    return stats
