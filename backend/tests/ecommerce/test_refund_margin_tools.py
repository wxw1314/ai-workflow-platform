"""Task 8: 退款率与毛利安全垫查询、证据与工具测试。"""

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlmodel import Session

from app.domains.analysis.agent_tools import ToolCallGuard, build_analysis_tools
from app.domains.analysis.masking import MaskingService
from app.domains.analysis.query_schemas import QueryContext
from app.models import User
from app.models_ecommerce import (
    Platform,
    PricingFeeConfig,
    Product,
    ProductCost,
    ProductDailyMetric,
    ProductStatus,
    SourceType,
)


@pytest.fixture(autouse=True)
def _cleanup_created_users(db: Session):
    """测试结束后删除本文件创建的临时用户，避免残留数据影响其他用例。"""
    yield
    from sqlmodel import delete, select

    users = db.exec(select(User).where(User.email.like("rm-%@test.local"))).all()
    for user in users:
        db.delete(user)
    db.commit()


def _owner(db: Session) -> User:
    user = User(
        email=f"rm-{uuid.uuid4().hex[:8]}@test.local",
        hashed_password="x",
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _product(db: Session, owner: User, sku: str = "RM-1", price: str | None = "100") -> Product:
    p = Product(
        owner_id=owner.id,
        sku=sku,
        platform=Platform.taobao,
        title=f"商品{sku}",
        status=ProductStatus.active,
        list_price=Decimal(price) if price is not None else None,
        currency="CNY",
        source_type=SourceType.manual,
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    return p


def _metric(
    db: Session,
    owner: User,
    product: Product,
    day: date,
    *,
    revenue: str | None = None,
    refund: str | None = None,
    visits: int | None = None,
    orders: int | None = None,
) -> None:
    db.add(
        ProductDailyMetric(
            owner_id=owner.id,
            product_id=product.id,
            metric_date=day,
            revenue=Decimal(revenue) if revenue is not None else None,
            refund_amount=Decimal(refund) if refund is not None else None,
            visits=visits,
            orders=orders,
            units_sold=orders,
            currency="CNY",
            source_type=SourceType.manual,
        )
    )
    db.commit()


def _cost(db: Session, owner: User, product: Product, cost: str) -> None:
    db.add(
        ProductCost(
            owner_id=owner.id,
            product_id=product.id,
            unit_cost=Decimal(cost),
            currency="CNY",
            effective_from=datetime(2026, 1, 1, tzinfo=UTC),
            source_type=SourceType.manual,
        )
    )
    db.commit()


def _fee(db: Session, owner: User, product: Product, *, rate: str | None = None, fixed: str | None = None, currency: str = "CNY") -> None:
    db.add(
        PricingFeeConfig(
            owner_id=owner.id,
            product_id=product.id,
            platform=None,
            fee_type="platform_commission" if rate is not None else "shipping",
            rate=Decimal(rate) if rate is not None else None,
            fixed_amount=Decimal(fixed) if fixed is not None else None,
            fee_currency=currency if fixed is not None else None,
            source_note="测试费用",
            effective_from=datetime(2026, 1, 1, tzinfo=UTC),
        )
    )
    db.commit()


def _tools(db: Session, owner: User):
    guard = ToolCallGuard()
    guard.bind_masking(MaskingService(owner.id, db))
    tools = build_analysis_tools(
        session=db, context=QueryContext.for_owner(owner.id), guard=guard
    )
    return {t.name: t for t in tools}, guard


def test_refund_rate_computed_and_tiered(db: Session) -> None:
    from app.domains.analysis import query_service

    owner = _owner(db)
    p = _product(db, owner)
    _metric(db, owner, p, date(2026, 11, 1), revenue="1000", refund="100")
    _metric(db, owner, p, date(2026, 11, 2), revenue="1000", refund="100")
    # 紧邻前一个等长区间：0 退款
    _metric(db, owner, p, date(2026, 10, 30), revenue="1000", refund="0")
    _metric(db, owner, p, date(2026, 10, 31), revenue="1000", refund="0")
    result = query_service.refund_rate(
        db, QueryContext.for_owner(owner.id),
        product_id=p.id, date_from=date(2026, 11, 1), date_to=date(2026, 11, 2),
    )
    data = result.value
    assert data.status == "computed"
    assert data.refund_rate == Decimal("0.1000")
    assert data.coverage_days == 2
    assert data.days_in_range == 2
    assert data.previous_refund_rate == Decimal("0.0000")


def test_refund_rate_negative_adjustment_included(db: Session) -> None:
    from app.domains.analysis import query_service

    owner = _owner(db)
    p = _product(db, owner)
    _metric(db, owner, p, date(2026, 11, 1), revenue="1000", refund="100")
    _metric(db, owner, p, date(2026, 11, 2), revenue="1000", refund="-50")
    result = query_service.refund_rate(
        db, QueryContext.for_owner(owner.id),
        product_id=p.id, date_from=date(2026, 11, 1), date_to=date(2026, 11, 2),
    )
    assert result.value.status == "computed"
    # (100 + -50) / (1000 + 1000) = 0.025
    assert result.value.refund_rate == Decimal("0.0250")


def test_refund_rate_no_data_not_computable(db: Session) -> None:
    from app.domains.analysis import query_service

    owner = _owner(db)
    p = _product(db, owner)
    _metric(db, owner, p, date(2026, 11, 1), revenue="0", refund="0")
    result = query_service.refund_rate(
        db, QueryContext.for_owner(owner.id),
        product_id=p.id, date_from=date(2026, 11, 1), date_to=date(2026, 11, 1),
    )
    assert result.value.status == "not_computable"
    assert result.value.refund_rate is None


def test_refund_rate_tool_masked_and_evidence(db: Session) -> None:
    owner = _owner(db)
    p = _product(db, owner)
    _metric(db, owner, p, date(2026, 11, 1), revenue="1000", refund="100")
    tools, guard = _tools(db, owner)
    result = json.loads(tools["query_refund_rate"].invoke({
        "product_id": str(p.id),
        "date_from": "2026-11-01",
        "date_to": "2026-11-01",
    }))
    assert result["ok"] is True
    data = result["data"]
    assert data["status"] == "computed"
    assert data["refund_tier"] == "high"
    assert "refund_rate" not in data
    assert "refund_amount_total" not in data
    assert "revenue_total" not in data
    assert data["trend_tier"] in {"up", "down", "flat", "unknown"}
    assert result["evidence_ids"], "应生成 refund_rate 证据 ID"
    # reveals 记录真实退款率
    evidence_reveals = [r for r in guard.reveals if r.kind == "evidence"]
    assert any(r.metric == "refund_rate" and r.value == "0.1000" for r in evidence_reveals)


def test_margin_cushion_computed_and_masked(db: Session) -> None:
    from app.domains.analysis import query_service

    owner = _owner(db)
    p = _product(db, owner, price="100")
    _cost(db, owner, p, "40")
    _fee(db, owner, p, rate="0.1")  # 10 元
    # 安全垫 = (100 - 40 - 10) / 100 = 0.5 → healthy
    result = query_service.margin_cushion(
        db, QueryContext.for_owner(owner.id), product_id=p.id
    )
    data = result.value
    assert data.status == "computed"
    assert data.cushion_rate == Decimal("0.5000")
    assert data.currency == "CNY"


def test_margin_cushion_missing_cost_is_not_computable(db: Session) -> None:
    from app.domains.analysis import query_service

    owner = _owner(db)
    p = _product(db, owner, price="100")
    result = query_service.margin_cushion(
        db, QueryContext.for_owner(owner.id), product_id=p.id
    )
    assert result.value.status == "not_computable"
    assert result.value.cushion_rate is None
    assert result.value.limitations


def test_margin_cushion_missing_price_is_not_computable(db: Session) -> None:
    from app.domains.analysis import query_service

    owner = _owner(db)
    p = _product(db, owner, price=None)
    _cost(db, owner, p, "40")
    result = query_service.margin_cushion(
        db, QueryContext.for_owner(owner.id), product_id=p.id
    )
    assert result.value.status == "not_computable"
    assert result.value.cushion_rate is None


def test_margin_cushion_fee_currency_mismatch_is_not_computable(db: Session) -> None:
    from app.domains.analysis import query_service

    owner = _owner(db)
    p = _product(db, owner, price="100")
    _cost(db, owner, p, "40")
    _fee(db, owner, p, fixed="5", currency="USD")
    result = query_service.margin_cushion(
        db, QueryContext.for_owner(owner.id), product_id=p.id
    )
    assert result.value.status == "not_computable"
    assert result.value.cushion_rate is None
    assert any("currency" in note for note in result.value.limitations)


def test_margin_cushion_tool_masked_and_evidence(db: Session) -> None:
    owner = _owner(db)
    p = _product(db, owner, price="100")
    _cost(db, owner, p, "40")
    tools, guard = _tools(db, owner)
    result = json.loads(tools["query_margin_cushion"].invoke({"product_id": str(p.id)}))
    assert result["ok"] is True
    data = result["data"]
    assert data["status"] == "computed"
    assert data["margin_tier"] in {"negative", "thin", "normal", "healthy"}
    for leaked in ("cushion_rate", "list_price", "unit_cost", "total_fees"):
        assert leaked not in data
    assert result["evidence_ids"]
    evidence_reveals = [r for r in guard.reveals if r.kind == "evidence"]
    assert any(r.metric == "margin_cushion" for r in evidence_reveals)


def test_new_tools_in_whitelist() -> None:
    from app.domains.analysis.agent_tools import ANALYSIS_TOOL_NAMES

    assert "query_refund_rate" in ANALYSIS_TOOL_NAMES
    assert "query_margin_cushion" in ANALYSIS_TOOL_NAMES
