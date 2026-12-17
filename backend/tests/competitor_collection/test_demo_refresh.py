"""近期模拟数据追加：独立 SQLite 验证，不连接项目数据库。"""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import CheckConstraint, MetaData, event
from sqlmodel import Session, create_engine, select

from app.domains.sales.demo_refresh import refresh_demo_data
from app.models import User
from app.models_ecommerce import (
    CollectionRun,
    Competitor,
    CompetitorProduct,
    CompetitorSnapshot,
    Order,
    OrderItem,
    Platform,
    Product,
    ProductDailyMetric,
    SourceType,
)

NOW = datetime(2026, 12, 16, 10, tzinfo=UTC)


@pytest.fixture
def demo_store():
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def foreign_keys(connection, _record):
        connection.execute("PRAGMA foreign_keys=ON")

    metadata = MetaData()
    for model in (
        User,
        Product,
        Order,
        OrderItem,
        ProductDailyMetric,
        Competitor,
        CompetitorProduct,
        CollectionRun,
        CompetitorSnapshot,
    ):
        table = model.__table__.to_metadata(metadata)
        for constraint in list(table.constraints):
            if isinstance(constraint, CheckConstraint) and " ~ " in str(
                constraint.sqltext
            ):
                table.constraints.remove(constraint)
                table.append_constraint(CheckConstraint("length(currency) = 3"))
    metadata.create_all(engine)
    owner = uuid4()
    other = uuid4()
    with Session(engine) as session:
        session.add_all(
            [
                User(id=owner, email="demo@example.com", hashed_password="unused"),
                User(id=other, email="other@example.com", hashed_password="unused"),
            ]
        )
        session.flush()
        for index, (user, demo) in enumerate(
            ((owner, True), (owner, False), (other, True))
        ):
            session.add(
                Product(
                    owner_id=user,
                    sku=f"TEST-{index}",
                    title="测试",
                    platform=Platform.taobao,
                    list_price=Decimal("100"),
                    is_demo=demo,
                    source_type=SourceType.demo if demo else SourceType.manual,
                )
            )
        cp = Competitor(
            owner_id=owner,
            name="模拟店铺",
            platform=Platform.taobao,
            is_demo=True,
            source_type=SourceType.demo,
        )
        session.add(cp)
        session.flush()
        session.add(
            CompetitorProduct(
                owner_id=owner,
                competitor_id=cp.id,
                external_id="DEMO-1",
                display_name="模拟竞品",
                is_demo=True,
                source_type=SourceType.demo,
            )
        )
        session.commit()
    yield engine, owner, other
    engine.dispose()


def test_refresh_consistency_scope_and_idempotence(demo_store):
    engine, owner, other = demo_store
    with Session(engine) as session:
        stats = refresh_demo_data(session=session, owner_id=owner, now=NOW, days=3)
        session.commit()
        assert stats["products"] == 1
        assert stats["metrics"] == 3
        assert stats["snapshots"] == 3
        metrics = session.exec(select(ProductDailyMetric)).all()
        for metric in metrics:
            orders = session.exec(select(Order).where(Order.owner_id == owner)).all()
            orders = [o for o in orders if o.ordered_at.date() == metric.metric_date]
            items = session.exec(
                select(OrderItem).where(OrderItem.order_id.in_([o.id for o in orders]))
            ).all()
            assert metric.orders == len(orders)
            assert metric.units_sold == sum(i.quantity for i in items)
            assert metric.revenue == sum((i.line_amount for i in items), Decimal("0"))
            assert all(o.ordered_at <= NOW and o.paid_at <= NOW for o in orders)
            assert metric.is_demo and metric.source_type == SourceType.demo
        snapshots = session.exec(select(CompetitorSnapshot)).all()
        assert all(
            s.is_demo and s.source_type == SourceType.demo and s.observed_at <= NOW
            for s in snapshots
        )
        assert session.exec(select(Order).where(Order.owner_id == other)).all() == []
        untouched = session.exec(
            select(Product).where(Product.owner_id == owner, Product.is_demo.is_(False))
        ).one()
        assert (
            session.exec(
                select(ProductDailyMetric).where(
                    ProductDailyMetric.product_id == untouched.id
                )
            ).all()
            == []
        )
        second = refresh_demo_data(session=session, owner_id=owner, now=NOW, days=3)
        session.commit()
        assert second["metrics"] == second["orders"] == second["snapshots"] == 0


def test_existing_metrics_and_history_are_preserved(demo_store):
    engine, owner, _ = demo_store
    with Session(engine) as session:
        product = session.exec(
            select(Product).where(Product.owner_id == owner, Product.is_demo.is_(True))
        ).one()
        metric = ProductDailyMetric(
            owner_id=owner,
            product_id=product.id,
            metric_date=NOW.date(),
            units_sold=999,
            revenue=Decimal("999"),
            currency="CNY",
            source_type=SourceType.demo,
            is_demo=True,
        )
        session.add(metric)
        session.commit()
        stats = refresh_demo_data(session=session, owner_id=owner, now=NOW, days=2)
        session.commit()
        session.refresh(metric)
        assert metric.units_sold == 999
        assert stats["metrics"] == 1
        assert stats["skipped_days"] == 1


def test_refresh_can_be_rolled_back(demo_store):
    engine, owner, _ = demo_store
    with Session(engine) as session:
        refresh_demo_data(session=session, owner_id=owner, now=NOW, days=2)
        session.rollback()
        assert session.exec(select(Order)).all() == []
        assert session.exec(select(CompetitorSnapshot)).all() == []


@pytest.mark.parametrize("days", [0, 91])
def test_invalid_days_rejected(demo_store, days):
    engine, owner, _ = demo_store
    with Session(engine) as session, pytest.raises(ValueError):
        refresh_demo_data(session=session, owner_id=owner, now=NOW, days=days)
