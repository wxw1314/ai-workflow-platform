"""EC-016 演示数据集生成与重置（确定性、可重复、场景完整）。

生成函数不使用 now() 或无种子随机数，所有时间点固定，保证可复现。
日指标由订单推导，复用 EC-011/012 口径；促销直接构造。
"""

import uuid
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from pydantic import BaseModel
from sqlmodel import Session, delete, select

from app.domains.sales.metrics_service import business_date
from app.domains.sales.service import SALES_COUNTED_STATUSES, net_line_amount
from app.models_ecommerce import (
    InventorySnapshot,
    Order,
    OrderItem,
    OrderStatus,
    Platform,
    Product,
    ProductDailyMetric,
    ProductStatus,
    Promotion,
    PromotionDiscountType,
    PromotionProduct,
    PromotionStatus,
    SourceType,
)


class ResetNotAllowedError(Exception):
    """重置在当前环境下不被允许。"""


class OrderItemData(BaseModel):
    product_sku: str
    quantity: int
    unit_price: Decimal
    line_amount: Decimal
    refund_quantity: int | None = None


class OrderData(BaseModel):
    order_no: str
    platform: Platform
    status: OrderStatus
    ordered_at: datetime
    paid_at: datetime | None
    currency: str
    total_amount: Decimal
    refund_amount: Decimal | None
    customer_ref: str | None
    items: list[OrderItemData]


class ProductData(BaseModel):
    sku: str
    platform: Platform
    title: str
    category: str
    list_price: Decimal
    currency: str = 'CNY'


class MetricData(BaseModel):
    product_sku: str
    platform: Platform
    metric_date: date
    visits: int | None
    orders: int | None
    units_sold: int | None
    revenue: Decimal | None
    refund_amount: Decimal | None
    currency: str = 'CNY'
    coverage_note: str | None = None


class InventoryData(BaseModel):
    product_sku: str
    platform: Platform
    observed_at: datetime
    quantity_on_hand: int | None
    collected_at: datetime | None


class PromotionData(BaseModel):
    name: str
    discount_type: PromotionDiscountType
    discount_value: Decimal
    starts_at: datetime
    ends_at: datetime | None
    product_skus: list[str]
    status: PromotionStatus = PromotionStatus.active


class DemoDataset(BaseModel):
    products: list[ProductData]
    orders: list[OrderData]
    metrics: list[MetricData]
    inventory: list[InventoryData]
    promotions: list[PromotionData]


BASE_TIME = datetime(2026, 10, 1, 0, 0, tzinfo=UTC)


def build_demo_dataset() -> DemoDataset:
    """生成确定性演示数据集，覆盖增长/下滑、促销、缺失、异常等场景。"""
    products = _build_products()
    orders = _build_orders(products)
    metrics = _build_metrics(products, orders)
    inventory = _build_inventory(products)
    promotions = _build_promotions(products)
    return DemoDataset(
        products=products,
        orders=orders,
        metrics=metrics,
        inventory=inventory,
        promotions=promotions,
    )


def _build_products() -> list[ProductData]:
    """20 个场景商品。"""
    result = []
    platforms = [Platform.taobao, Platform.jd, Platform.pdd, Platform.douyin]
    categories = ['服装', '数码', '家居', '美妆', '食品']
    for i in range(20):
        result.append(
            ProductData(
                sku=f'DS-{i + 1:03d}',
                platform=platforms[i % len(platforms)],
                title=f'演示商品{i + 1}',
                category=categories[i % len(categories)],
                list_price=Decimal(f'{(i + 1) * 10 + 50}.00'),
                currency='CNY',
            )
        )
    return result


def _build_orders(products: list[ProductData]) -> list[OrderData]:
    """约 300 单，覆盖多种状态、部分退款、不同时间。"""
    result = []
    statuses = [
        OrderStatus.paid,
        OrderStatus.completed,
        OrderStatus.shipped,
        OrderStatus.cancelled,
        OrderStatus.refunded,
        OrderStatus.pending_payment,
    ]
    for i in range(300):
        product = products[i % len(products)]
        status = statuses[i % len(statuses)]
        quantity = (i % 3) + 1
        unit_price = product.list_price
        line_amount = (unit_price * quantity).quantize(Decimal('0.01'))
        # 部分退款：10% 的 completed 订单
        has_refund = (status == OrderStatus.completed and quantity > 1 and i % 5 == 1)
        refund_quantity = 1 if has_refund else None
        refund_amount = (
            (unit_price * refund_quantity).quantize(Decimal('0.01'))
            if refund_quantity
            else (line_amount if status == OrderStatus.refunded else None)
        )
        ordered_at = BASE_TIME + timedelta(hours=i * 2)
        paid = status not in (OrderStatus.pending_payment, OrderStatus.cancelled)
        result.append(
            OrderData(
                order_no=f'DSO-{i + 1:05d}',
                platform=product.platform,
                status=status,
                ordered_at=ordered_at,
                paid_at=ordered_at + timedelta(minutes=10) if paid else None,
                currency='CNY',
                total_amount=line_amount,
                refund_amount=refund_amount,
                customer_ref=None,
                items=[
                    OrderItemData(
                        product_sku=product.sku,
                        quantity=quantity,
                        unit_price=unit_price,
                        line_amount=line_amount,
                        refund_quantity=refund_quantity,
                    )
                ],
            )
        )
    return result


def _build_metrics(products: list[ProductData], orders: list[OrderData]) -> list[MetricData]:
    """日指标由订单推导，故意留一些缺失（NULL）。"""
    # 先按 (sku, 业务日) 聚合订单
    agg = defaultdict(lambda: {'orders': 0, 'units': 0, 'revenue': Decimal('0.00')})
    for o in orders:
        if o.status not in SALES_COUNTED_STATUSES:
            continue
        day = business_date(o.ordered_at)
        for it in o.items:
            key = (it.product_sku, day)
            agg[key]['orders'] += 1
            agg[key]['units'] += it.quantity - (it.refund_quantity or 0)
            agg[key]['revenue'] += net_line_amount(it.line_amount, it.quantity, it.refund_quantity)

    result = []
    for (sku, day), val in agg.items():
        # 10% 的日期刻意缺失流量
        visits = None if hash((sku, day)) % 10 == 0 else val['orders'] * 50
        # 5% 的日期有负向退款调整
        refund = Decimal('-5.00') if hash((sku, day)) % 20 == 0 else None
        product = next(p for p in products if p.sku == sku)
        result.append(
            MetricData(
                product_sku=sku,
                platform=product.platform,
                metric_date=day,
                visits=visits,
                orders=val['orders'],
                units_sold=val['units'],
                revenue=val['revenue'],
                refund_amount=refund,
                currency='CNY',
            )
        )
    # 额外加一些全缺失的日期（确保不与已有的日期冲突）
    existing_keys = {(m.product_sku, m.metric_date) for m in result}
    for i in range(5):
        p = products[i]
        missing_date = (BASE_TIME + timedelta(days=100 + i * 7)).date()
        if (p.sku, missing_date) not in existing_keys:
            result.append(
                MetricData(
                    product_sku=p.sku,
                    platform=p.platform,
                    metric_date=missing_date,
                    visits=None,
                    orders=None,
                    units_sold=None,
                    revenue=None,
                    refund_amount=None,
                    currency='CNY',
                    coverage_note='数据采集中断',
                )
            )
    return result


def _build_inventory(products: list[ProductData]) -> list[InventoryData]:
    """库存快照，覆盖零库存、未知、延迟采集。"""
    result = []
    for i, p in enumerate(products):
        for d in range(0, 60, 3):
            observed = BASE_TIME + timedelta(days=d, hours=8)
            # 10% 未知，10% 零库存，其余正常
            if i % 10 == 0 and d % 9 == 0:
                qty = None
            elif i % 10 == 1 and d % 9 == 1:
                qty = 0
            else:
                qty = 100 + i * 10 - d * 2
                qty = max(0, qty)
            # 20% 延迟超过 24 小时
            delay = timedelta(hours=30) if (i + d) % 5 == 0 else timedelta(minutes=5)
            result.append(
                InventoryData(
                    product_sku=p.sku,
                    platform=p.platform,
                    observed_at=observed,
                    quantity_on_hand=qty,
                    collected_at=observed + delay,
                )
            )
    return result


def _build_promotions(products: list[ProductData]) -> list[PromotionData]:
    """促销，覆盖重叠、折扣异常。"""
    result = [
        PromotionData(
            name='双11大促',
            discount_type=PromotionDiscountType.percent_off,
            discount_value=Decimal('85.00'),
            starts_at=BASE_TIME + timedelta(days=10),
            ends_at=BASE_TIME + timedelta(days=12),
            product_skus=[p.sku for p in products[:5]],
            status=PromotionStatus.active,
        ),
        PromotionData(
            name='限时秒杀',
            discount_type=PromotionDiscountType.amount_off,
            discount_value=Decimal('20.00'),
            starts_at=BASE_TIME + timedelta(days=11),
            ends_at=BASE_TIME + timedelta(days=11, hours=12),
            product_skus=[products[2].sku, products[3].sku],  # 与上一个重叠
            status=PromotionStatus.active,
        ),
        # 折扣异常
        PromotionData(
            name='异常促销1',
            discount_type=PromotionDiscountType.percent_off,
            discount_value=Decimal('105.00'),  # 超过 100
            starts_at=BASE_TIME + timedelta(days=20),
            ends_at=BASE_TIME + timedelta(days=21),
            product_skus=[products[6].sku],
            status=PromotionStatus.active,
        ),
        PromotionData(
            name='异常促销2',
            discount_type=PromotionDiscountType.amount_off,
            discount_value=Decimal('0.00'),  # 金额为 0
            starts_at=BASE_TIME + timedelta(days=25),
            ends_at=None,
            product_skus=[products[7].sku],
            status=PromotionStatus.active,
        ),
    ]
    return result


def check_reset_allowed(*, fastapi_env: str | None, allow_reset: bool) -> None:
    """检查是否允许重置。仅 development 或显式标志才允许。"""
    if fastapi_env == 'development' or allow_reset:
        return
    raise ResetNotAllowedError(
        'Reset not allowed: set FASTAPI_ENV=development or pass --allow-reset'
    )


def seed_demo_dataset(session: Session, owner_id: uuid.UUID) -> dict[str, int]:
    """种子演示数据集。幂等：已存在的行跳过（商品按 sku+platform，订单按 order_no+platform）。"""
    ds = build_demo_dataset()
    stats = {'products': 0, 'orders': 0, 'order_items': 0, 'metrics': 0, 'inventory': 0, 'promotions': 0}

    # 商品
    product_map = {}
    for p in ds.products:
        existing = session.exec(
            select(Product).where(
                Product.owner_id == owner_id,
                Product.platform == p.platform,
                Product.sku == p.sku,
            )
        ).first()
        if existing:
            product_map[p.sku] = existing
            continue
        product = Product(
            owner_id=owner_id,
            sku=p.sku,
            platform=p.platform,
            title=p.title,
            category=p.category,
            list_price=p.list_price,
            currency=p.currency,
            status=ProductStatus.active,
            source_type=SourceType.demo,
            is_demo=True,
        )
        session.add(product)
        session.flush()
        product_map[p.sku] = product
        stats['products'] += 1

    # 订单与明细
    for o in ds.orders:
        existing = session.exec(
            select(Order.id).where(
                Order.owner_id == owner_id,
                Order.platform == o.platform,
                Order.order_no == o.order_no,
            )
        ).first()
        if existing:
            continue
        order = Order(
            owner_id=owner_id,
            order_no=o.order_no,
            platform=o.platform,
            status=o.status,
            ordered_at=o.ordered_at,
            paid_at=o.paid_at,
            currency=o.currency,
            total_amount=o.total_amount,
            refund_amount=o.refund_amount,
            customer_ref=o.customer_ref,
            source_type=SourceType.demo,
            is_demo=True,
        )
        session.add(order)
        session.flush()
        stats['orders'] += 1
        for it in o.items:
            session.add(
                OrderItem(
                    owner_id=owner_id,
                    order_id=order.id,
                    product_id=product_map[it.product_sku].id,
                    quantity=it.quantity,
                    unit_price=it.unit_price,
                    line_amount=it.line_amount,
                    refund_quantity=it.refund_quantity,
                    currency=o.currency,
                    source_type=SourceType.demo,
                    is_demo=True,
                )
            )
            stats['order_items'] += 1

    # 日指标
    for m in ds.metrics:
        existing = session.exec(
            select(ProductDailyMetric.id).where(
                ProductDailyMetric.owner_id == owner_id,
                ProductDailyMetric.product_id == product_map[m.product_sku].id,
                ProductDailyMetric.metric_date == m.metric_date,
            )
        ).first()
        if existing:
            continue
        session.add(
            ProductDailyMetric(
                owner_id=owner_id,
                product_id=product_map[m.product_sku].id,
                metric_date=m.metric_date,
                visits=m.visits,
                orders=m.orders,
                units_sold=m.units_sold,
                revenue=m.revenue,
                refund_amount=m.refund_amount,
                currency=m.currency,
                coverage_note=m.coverage_note,
                source_type=SourceType.demo,
                is_demo=True,
            )
        )
        stats['metrics'] += 1

    # 库存
    for inv in ds.inventory:
        existing = session.exec(
            select(InventorySnapshot.id).where(
                InventorySnapshot.owner_id == owner_id,
                InventorySnapshot.product_id == product_map[inv.product_sku].id,
                InventorySnapshot.observed_at == inv.observed_at,
            )
        ).first()
        if existing:
            continue
        session.add(
            InventorySnapshot(
                owner_id=owner_id,
                product_id=product_map[inv.product_sku].id,
                quantity_on_hand=inv.quantity_on_hand,
                observed_at=inv.observed_at,
                collected_at=inv.collected_at,
                source_type=SourceType.demo,
                is_demo=True,
            )
        )
        stats['inventory'] += 1

    # 促销
    for promo_data in ds.promotions:
        # 促销按 name + owner 判断是否存在（没有唯一约束，简化为按 name）
        existing = session.exec(
            select(Promotion.id).where(
                Promotion.owner_id == owner_id,
                Promotion.name == promo_data.name,
            )
        ).first()
        if existing:
            continue
        promo = Promotion(
            owner_id=owner_id,
            name=promo_data.name,
            status=promo_data.status,
            discount_type=promo_data.discount_type,
            discount_value=promo_data.discount_value,
            starts_at=promo_data.starts_at,
            ends_at=promo_data.ends_at,
            source_type=SourceType.demo,
            is_demo=True,
        )
        session.add(promo)
        session.flush()
        for sku in promo_data.product_skus:
            session.add(
                PromotionProduct(
                    owner_id=owner_id,
                    promotion_id=promo.id,
                    product_id=product_map[sku].id,
                )
            )
        stats['promotions'] += 1

    session.commit()
    return stats


def reset_demo_dataset(session: Session, owner_id: uuid.UUID) -> dict[str, int]:
    """重置：删除目标 owner 的所有 is_demo=True 数据。商品级联清理指标、库存、促销关联。"""
    stats = {}
    # 先删订单（触发明细级联），避免 RESTRICT
    result = session.exec(
        delete(Order).where(Order.owner_id == owner_id, Order.is_demo == True)  # noqa: E712
    )
    stats['orders'] = result.rowcount  # type: ignore[attr-defined]

    # 再删促销（级联清理关联表）
    result = session.exec(
        delete(Promotion).where(Promotion.owner_id == owner_id, Promotion.is_demo == True)  # noqa: E712
    )
    stats['promotions'] = result.rowcount  # type: ignore[attr-defined]

    # 最后删商品（级联清理日指标、库存）
    result = session.exec(
        delete(Product).where(Product.owner_id == owner_id, Product.is_demo == True)  # noqa: E712
    )
    stats['products'] = result.rowcount  # type: ignore[attr-defined]

    session.commit()
    return stats
