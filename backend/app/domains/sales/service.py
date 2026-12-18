"""销售域 Service（EC-011）：销售口径、订单导入、只读查询。

口径：paid / shipped / completed 计入销售额；pending_payment / cancelled /
closed / refunded 不计入。部分退款不改订单状态，按退款件数比例折算明细净额。
Service 不依赖 FastAPI；所有查询带 owner_id。
"""

import uuid
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, func, select

from app.domains.sales.schemas import (
    ImportRejection,
    ImportReport,
    ImportWarning,
    OrderImport,
)
from app.models_ecommerce import (
    Order,
    OrderItem,
    OrderStatus,
    Platform,
    Product,
    SourceType,
)

MAX_PAGE_LIMIT = 100
MAX_IMPORT_ORDERS = 1000
CENT = Decimal("0.01")

SALES_COUNTED_STATUSES: frozenset[OrderStatus] = frozenset(
    {OrderStatus.paid, OrderStatus.shipped, OrderStatus.completed}
)


class OrderNotFoundError(Exception):
    """订单不存在或不属于该 owner。"""


def is_sales_counted(status: OrderStatus) -> bool:
    return status in SALES_COUNTED_STATUSES


def net_line_amount(
    line_amount: Decimal, quantity: int, refund_quantity: int | None
) -> Decimal:
    """明细净额 = 行金额 × (数量 − 退款件数) / 数量，四舍五入到分。"""
    if quantity <= 0:
        raise ValueError("quantity must be positive")
    refunded = refund_quantity or 0
    if refunded < 0 or refunded > quantity:
        raise ValueError("refund_quantity out of range")
    net = line_amount * Decimal(quantity - refunded) / Decimal(quantity)
    return net.quantize(CENT, rounding=ROUND_HALF_UP)


def _check_order(order_in: OrderImport) -> str | None:
    """返回拒绝原因；None 表示通过。"""
    for item in order_in.items:
        if item.currency is not None and item.currency != order_in.currency:
            return "item currency differs from order currency"
        if item.refund_quantity is not None and item.refund_quantity > item.quantity:
            return "refund_quantity exceeds quantity"
    return None


def import_orders(
    *, session: Session, owner_id: uuid.UUID, orders: list[OrderImport]
) -> ImportReport:
    """幂等导入。(owner, platform, order_no) 已存在则跳过；
    单个订单校验失败只拒绝该订单，不产生部分写入。
    报告只含订单号和原因，不含客户信息。
    """
    if len(orders) > MAX_IMPORT_ORDERS:
        raise ValueError(f"at most {MAX_IMPORT_ORDERS} orders per import")
    report = ImportReport()
    for order_in in orders:
        no = order_in.order_no
        exists = session.exec(
            select(Order.id).where(
                Order.owner_id == owner_id,
                Order.platform == order_in.platform,
                Order.order_no == no,
            )
        ).first()
        if exists is not None:
            report.skipped += 1
            continue
        reason = _check_order(order_in)
        products: dict[str, Product] = {}
        if reason is None:
            for item in order_in.items:
                product = session.exec(
                    select(Product).where(
                        Product.owner_id == owner_id,
                        Product.platform == order_in.platform,
                        Product.sku == item.product_sku,
                    )
                ).first()
                if product is None:
                    reason = "product not found"
                    break
                products[item.product_sku] = product
        if reason is not None:
            report.rejected.append(ImportRejection(order_no=no, reason=reason))
            continue
        try:
            with session.begin_nested():
                order = Order(
                    owner_id=owner_id,
                    order_no=no,
                    platform=order_in.platform,
                    status=order_in.status,
                    ordered_at=order_in.ordered_at,
                    paid_at=order_in.paid_at,
                    currency=order_in.currency,
                    total_amount=order_in.total_amount,
                    discount_amount=order_in.discount_amount,
                    refund_amount=order_in.refund_amount,
                    customer_ref=order_in.customer_ref,
                    source_type=SourceType.import_,
                )
                session.add(order)
                session.flush()
                for item in order_in.items:
                    session.add(
                        OrderItem(
                            owner_id=owner_id,
                            order_id=order.id,
                            product_id=products[item.product_sku].id,
                            quantity=item.quantity,
                            unit_price=item.unit_price,
                            line_amount=item.line_amount,
                            discount_amount=item.discount_amount,
                            refund_quantity=item.refund_quantity,
                            currency=order_in.currency,
                            source_type=SourceType.import_,
                        )
                    )
                session.flush()
        except IntegrityError:
            report.rejected.append(
                ImportRejection(order_no=no, reason="database constraint violation")
            )
            continue
        report.inserted += 1
        if order_in.items:
            items_sum = sum((i.line_amount for i in order_in.items), Decimal("0"))
            if items_sum != order_in.total_amount:
                diff = order_in.total_amount - items_sum
                report.warnings.append(
                    ImportWarning(
                        order_no=no,
                        message=(
                            f"order total {order_in.total_amount} differs from "
                            f"item sum {items_sum} (diff {diff})"
                        ),
                    )
                )
    session.commit()
    return report


def list_orders(
    *,
    session: Session,
    owner_id: uuid.UUID,
    skip: int = 0,
    limit: int = 20,
    status: OrderStatus | None = None,
    platform: Platform | None = None,
    ordered_from: datetime | None = None,
    ordered_to: datetime | None = None,
    view_all: bool = False,
) -> tuple[list[Order], int]:
    limit = min(limit, MAX_PAGE_LIMIT)
    conditions = [] if view_all else [Order.owner_id == owner_id]
    if status is not None:
        conditions.append(Order.status == status)
    if platform is not None:
        conditions.append(Order.platform == platform)
    if ordered_from is not None:
        conditions.append(Order.ordered_at >= ordered_from)
    if ordered_to is not None:
        conditions.append(Order.ordered_at < ordered_to)
    total = session.exec(
        select(func.count()).select_from(Order).where(*conditions)
    ).one()
    stmt = (
        select(Order)
        .where(*conditions)
        .order_by(Order.ordered_at.desc(), Order.id)  # type: ignore[attr-defined]
        .offset(skip)
        .limit(limit)
    )
    return list(session.exec(stmt).all()), total


def get_order(
    *,
    session: Session,
    owner_id: uuid.UUID,
    order_id: uuid.UUID,
    view_all: bool = False,
) -> Order:
    order = session.get(Order, order_id)
    if order is None or (not view_all and order.owner_id != owner_id):
        raise OrderNotFoundError(order_id)
    return order


def list_order_items(
    *,
    session: Session,
    owner_id: uuid.UUID,
    order_id: uuid.UUID,
    view_all: bool = False,
) -> list[OrderItem]:
    get_order(session=session, owner_id=owner_id, order_id=order_id, view_all=view_all)
    conditions = [OrderItem.order_id == order_id]
    if not view_all:
        conditions.append(OrderItem.owner_id == owner_id)
    stmt = (
        select(OrderItem)
        .where(*conditions)
        .order_by(OrderItem.created_at, OrderItem.id)  # type: ignore[arg-type]
    )
    return list(session.exec(stmt).all())
