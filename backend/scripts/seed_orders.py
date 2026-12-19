#!/usr/bin/env python
"""seed_orders.py — 向超管账户插入演示订单数据（is_demo=True）。

前置：先运行 seed_products.py，订单明细按 (platform, sku) 引用已有商品。

用法：
    cd backend
    python scripts/seed_orders.py

重复运行安全：已存在的 (owner_id, platform, order_no) 跳过，不报错。
金额使用 Decimal，订单总额与明细汇总保持一致；不写入 customer_ref。
"""

import sys
from pathlib import Path

# 把 backend/ 加入 sys.path，使 app.* 可导入
sys.path.insert(0, str(Path(__file__).parents[1]))

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlmodel import Session, select

from app.core.config import settings
from app.core.db import engine
from app.domains.sales.schemas import OrderImport, OrderItemImport
from app.domains.sales.service import import_orders
from app.models import User
from app.models_ecommerce import OrderStatus, Product

ORDER_COUNT = 60
BASE_TIME = datetime(2026, 10, 1, 8, 0, tzinfo=UTC)

# 循环使用的状态，覆盖计入与不计入销售额的各类订单
STATUS_CYCLE = [
    OrderStatus.completed,
    OrderStatus.paid,
    OrderStatus.shipped,
    OrderStatus.completed,
    OrderStatus.cancelled,
    OrderStatus.pending_payment,
    OrderStatus.closed,
    OrderStatus.refunded,
]


def build_orders(products: list[Product]) -> list[OrderImport]:
    orders: list[OrderImport] = []
    for i in range(ORDER_COUNT):
        product = products[i % len(products)]
        status = STATUS_CYCLE[i % len(STATUS_CYCLE)]
        quantity = (i % 3) + 1
        unit_price = (product.list_price or Decimal("50.00")).quantize(Decimal("0.01"))
        line_amount = (unit_price * quantity).quantize(Decimal("0.01"))
        # 少量部分退款订单：状态保持 completed，用 refund_quantity 表达
        refund_quantity = 1 if (status == OrderStatus.completed and quantity > 1 and i % 4 == 0) else None
        refund_amount = (
            (unit_price * refund_quantity).quantize(Decimal("0.01"))
            if refund_quantity
            else (line_amount if status == OrderStatus.refunded else None)
        )
        ordered_at = BASE_TIME + timedelta(hours=i * 7)
        paid = status not in (OrderStatus.pending_payment, OrderStatus.cancelled, OrderStatus.closed)
        orders.append(
            OrderImport(
                order_no=f"DEMO-ORD-{i + 1:05d}",
                platform=product.platform,
                status=status,
                ordered_at=ordered_at,
                paid_at=ordered_at + timedelta(minutes=5) if paid else None,
                currency="CNY",
                total_amount=line_amount,
                refund_amount=refund_amount,
                items=[
                    OrderItemImport(
                        product_sku=product.sku,
                        quantity=quantity,
                        unit_price=unit_price,
                        line_amount=line_amount,
                        refund_quantity=refund_quantity,
                    )
                ],
            )
        )
    return orders


def main() -> None:
    with Session(engine) as session:
        owner = session.exec(
            select(User).where(User.email == settings.FIRST_SUPERUSER)
        ).first()
        if not owner:
            print(f"超管用户 {settings.FIRST_SUPERUSER} 不存在，请先运行 prestart.sh")
            sys.exit(1)

        products = list(
            session.exec(
                select(Product)
                .where(Product.owner_id == owner.id, Product.is_demo == True)  # noqa: E712
                .order_by(Product.sku)
            ).all()
        )
        if not products:
            print("未找到演示商品，请先运行 scripts/seed_products.py")
            sys.exit(1)

        report = import_orders(
            session=session, owner_id=owner.id, orders=build_orders(products)
        )
        print(
            f"完成：插入 {report.inserted} 条，跳过 {report.skipped} 条（已存在），"
            f"拒绝 {len(report.rejected)} 条，警告 {len(report.warnings)} 条。"
        )


if __name__ == "__main__":
    main()
