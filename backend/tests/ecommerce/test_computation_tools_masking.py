"""Task 5: 计算工具缓存键修复、统一信封与结果脱敏测试。"""

import json

from app.domains.analysis.agent_tools import ToolCallGuard
from app.domains.analysis.computation_tools import build_computation_tools


def _tools(guard: ToolCallGuard | None = None):
    return {t.name: t for t in build_computation_tools(guard=guard)}


def _sales_json(**overrides) -> str:
    payload = {
        "currency": "CNY",
        "date_from": "2026-10-01",
        "date_to": "2026-10-31",
        "revenue": "100.00",
        "units_sold": 10,
        "order_count": 10,
        "days_in_range": 31,
    }
    payload.update(overrides)
    return json.dumps(payload)


def test_second_call_with_different_arguments_not_cached() -> None:
    """同一工具不同入参第二次调用不得命中缓存（旧缺陷：guard 传 {}）。"""
    guard = ToolCallGuard()
    tools = _tools(guard)
    base = _sales_json()
    current_a = _sales_json(
        date_from="2026-11-01", date_to="2026-11-30", days_in_range=30, revenue="120.00"
    )
    current_b = _sales_json(
        date_from="2026-11-01", date_to="2026-11-30", days_in_range=30, revenue="105.00"
    )
    r1 = json.loads(
        tools["calculate_sales_change"].invoke(
            {"base_json": base, "current_json": current_a}
        )
    )
    r2 = json.loads(
        tools["calculate_sales_change"].invoke(
            {"base_json": base, "current_json": current_b}
        )
    )
    assert guard.records[1].status == "ok", "不同入参不应被当作重复调用"
    assert r1["data"]["revenue_change"]["change_tier"] == "rise_over_20"
    assert r2["data"]["revenue_change"]["change_tier"] == "rise_5_to_20"
    assert (
        guard.records[1].raw_data["revenue_change"]["rate"]
        != guard.records[0].raw_data["revenue_change"]["rate"]
    )


def test_sales_change_result_masked() -> None:
    """模型结果只含指数与档位，不含绝对金额与精确变化率。"""
    guard = ToolCallGuard()
    tools = _tools(guard)
    result = json.loads(
        tools["calculate_sales_change"].invoke(
            {
                "base_json": _sales_json(),
                "current_json": _sales_json(
                    date_from="2026-11-01",
                    date_to="2026-11-30",
                    days_in_range=30,
                    revenue="120.00",
                    units_sold=12,
                    order_count=12,
                ),
            }
        )
    )
    assert result["source"] == "computation.calculate_sales_change"
    data = result["data"]
    assert data["status"] == "computed"
    assert "revenue" not in data["base"]
    assert data["base"]["revenue_index"] == "10.00"
    assert data["current"]["revenue_index"] == "12.00"
    change = data["revenue_change"]
    assert change["change_tier"] == "rise_over_20"
    assert "rate" not in change
    assert "absolute_change" not in change
    assert "base" not in change
    assert "current" not in change
    # 原始 payload 仍保留真实值
    assert json.loads(guard.records[0].result)["data"]["revenue_change"]["change_tier"] == "rise_over_20"


def test_price_gap_result_masked() -> None:
    guard = ToolCallGuard()
    tools = _tools(guard)
    import uuid

    competitors = [
        {
            "snapshot_id": str(uuid.uuid4()),
            "price": "80.00",
            "currency": "CNY",
            "observed_at": "2026-11-01T00:00:00+00:00",
            "collected_at": "2026-11-01T01:00:00+00:00",
            "label": "竞品A",
        }
    ]
    result = json.loads(
        tools["calculate_price_gap"].invoke(
            {
                "product_id": str(uuid.uuid4()),
                "own_price_str": "100.00",
                "own_currency": "CNY",
                "competitors_json": json.dumps(competitors),
            }
        )
    )
    assert result["source"] == "computation.calculate_price_gap"
    data = result["data"]
    assert "own_price" not in data
    assert data["own_price_index"] == "113.64"
    item = data["items"][0]
    assert "competitor_price" not in item
    assert item["competitor_price_index"] == "90.91"
    assert "gap_amount" not in item
    assert "gap_index" in item
    assert item["change_tier"] == "drop_over_20" or item["change_tier"] != "unknown"
    summary = data["summary"]
    assert "average_gap_pct" not in summary
    assert summary["average_change_tier"] != "unknown"


def test_anomaly_result_masked() -> None:
    guard = ToolCallGuard()
    tools = _tools(guard)
    points = [
        {"date": f"2026-11-{i:02d}", "currency": "CNY", "revenue": "100.00"}
        for i in range(1, 8)
    ]
    points[3]["revenue"] = "10000.00"
    result = json.loads(
        tools["detect_sales_anomalies"].invoke(
            {
                "points_json": json.dumps(points),
                "date_from": "2026-11-01",
                "date_to": "2026-11-07",
                "metric": "revenue",
            }
        )
    )
    assert result["source"] == "computation.detect_sales_anomalies"
    data = result["data"]
    assert data["anomalies"], "应检出一个异常点"
    anomaly = data["anomalies"][0]
    assert "value" not in anomaly
    assert "baseline" not in anomaly
    assert "mad" not in anomaly
    assert anomaly["value_index"] is not None
    assert anomaly["score"] is not None


# --- Task 6: 转化率变化改服务端计算 ---

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlmodel import Session

from app.domains.analysis.query_schemas import QueryContext
from app.domains.sales.schemas import OrderImport, OrderItemImport
from app.domains.sales.service import import_orders
from app.models import User
from app.models_ecommerce import (
    Platform,
    Product,
    ProductDailyMetric,
    ProductStatus,
    SourceType,
)


def _owner(db: Session) -> User:
    user = User(
        email=f"conv-{uuid.uuid4().hex[:8]}@test.local",
        hashed_password="x",
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _product(db: Session, owner: User, sku: str = "CONV-1") -> Product:
    p = Product(
        owner_id=owner.id,
        sku=sku,
        platform=Platform.taobao,
        title="转化率商品",
        status=ProductStatus.active,
        list_price=Decimal("100"),
        currency="CNY",
        source_type=SourceType.manual,
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    return p


def _order(db: Session, owner: User, product: Product, order_no: str, when: datetime) -> None:
    report = import_orders(
        session=db,
        owner_id=owner.id,
        orders=[
            OrderImport(
                order_no=order_no,
                platform=Platform.taobao,
                status="paid",
                ordered_at=when,
                total_amount=Decimal("100.00"),
                items=[
                    OrderItemImport(
                        product_sku=product.sku,
                        quantity=1,
                        unit_price=Decimal("100.00"),
                        line_amount=Decimal("100.00"),
                    )
                ],
            )
        ],
    )
    assert not report.rejected, report.rejected


def _visits(db: Session, owner: User, product: Product, day, visits: int) -> None:
    db.add(
        ProductDailyMetric(
            owner_id=owner.id,
            product_id=product.id,
            metric_date=day,
            visits=visits,
            orders=1,
            units_sold=1,
            revenue=Decimal("100.00"),
            currency="CNY",
            source_type=SourceType.manual,
        )
    )
    db.commit()


def _conv_tools(db: Session, owner: User, guard: ToolCallGuard | None = None):
    guard = guard or ToolCallGuard()
    return {
        t.name: t for t in build_computation_tools(guard=guard, session=db, context=QueryContext.for_owner(owner.id))
    }, guard


def test_conversion_change_computed_server_side_with_tiers(db: Session) -> None:
    from datetime import date

    owner = _owner(db)
    product = _product(db, owner)
    # 基期 1 单 / 10 访客 = 0.10；对比期 2 单 / 10 访客 = 0.20 → +100%
    _order(db, owner, product, "CONV-B1", datetime(2026, 10, 2, 8, tzinfo=UTC))
    _order(db, owner, product, "CONV-C1", datetime(2026, 11, 2, 8, tzinfo=UTC))
    _order(db, owner, product, "CONV-C2", datetime(2026, 11, 3, 8, tzinfo=UTC))
    _visits(db, owner, product, date(2026, 10, 2), 10)
    _visits(db, owner, product, date(2026, 11, 2), 10)
    _visits(db, owner, product, date(2026, 11, 3), 0)
    tools, _ = _conv_tools(db, owner)
    result = json.loads(
        tools["calculate_conversion_change"].invoke(
            {
                "product_id": str(product.id),
                "base_date_from": "2026-10-01",
                "base_date_to": "2026-10-31",
                "current_date_from": "2026-11-01",
                "current_date_to": "2026-11-30",
            }
        )
    )
    assert result["ok"] is True
    assert result["source"] == "computation.calculate_conversion_change"
    data = result["data"]
    assert data["status"] == "computed"
    assert data["change_tier"] == "rise_over_20"
    assert data["direction"] == "up"
    for leaked in ("rate", "base_rate", "current_rate", "base_visits", "current_visits", "absolute_change"):
        assert leaked not in data, f"不应泄露 {leaked}"


def test_conversion_change_missing_visits_is_unknown(db: Session) -> None:
    owner = _owner(db)
    product = _product(db, owner)
    _order(db, owner, product, "CONV-N1", datetime(2026, 11, 2, 8, tzinfo=UTC))
    tools, _ = _conv_tools(db, owner)
    result = json.loads(
        tools["calculate_conversion_change"].invoke(
            {
                "product_id": str(product.id),
                "base_date_from": "2026-10-01",
                "base_date_to": "2026-10-31",
                "current_date_from": "2026-11-01",
                "current_date_to": "2026-11-30",
            }
        )
    )
    data = result["data"]
    assert data["status"] == "not_computable"
    assert data["change_tier"] == "unknown"
    assert data["reason"]
