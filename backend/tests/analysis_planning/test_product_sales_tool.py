"""使用真实工具、查询门面及结果模型，验证销量附带趋势时的序列化。"""

import json
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from app.domains.analysis import query_service
from app.domains.analysis.agent_tools import ToolCallGuard, build_analysis_tools
from app.domains.analysis.query_schemas import QueryContext
from app.domains.sales.performance_schemas import ProductTrend, TrendPoint
from app.domains.sales.stats_schemas import AggregateSales


@pytest.mark.parametrize(
    "days,include_trend,has_sales",
    [
        (7, True, True),
        (7, True, False),
        (62, True, True),
        (63, True, True),
        (7, False, True),
    ],
)
def test_product_sales_serializes_real_value_envelope(
    monkeypatch,
    days,
    include_trend,
    has_sales,
):
    session = MagicMock()
    owner_id, product_id = uuid4(), uuid4()
    start = date(2026, 10, 1)
    end = start + timedelta(days=days - 1)
    revenue = Decimal("120.50") if has_sales else Decimal("0")
    units = 3 if has_sales else 0
    aggregate = AggregateSales(
        product_id=product_id,
        date_from=start,
        date_to=end,
        days_in_range=days,
        days_with_orders=int(has_sales),
        currency="CNY",
        total_revenue=revenue,
        total_units_sold=units,
        order_count=int(has_sales),
    )
    trend = ProductTrend(
        product_id=product_id,
        date_from=start,
        date_to=end,
        days_in_range=days,
        days_with_orders=int(has_sales),
        currency="CNY",
        points=[
            TrendPoint(
                business_date=start, revenue=revenue, units_sold=units, order_count=1
            )
        ]
        if has_sales
        else [],
    )
    # 仅替换实际数据库查询；工具和门面都走生产实现，保留真实 QueryValue 契约。
    aggregate_query = MagicMock(return_value=aggregate)
    trend_query = MagicMock(return_value=trend)
    monkeypatch.setattr(query_service, "aggregate_sales", aggregate_query)
    monkeypatch.setattr(query_service, "performance_product_trend", trend_query)
    guard = ToolCallGuard()
    tools = {
        t.name: t
        for t in build_analysis_tools(
            session=session,
            context=QueryContext.for_owner(owner_id),
            guard=guard,
        )
    }
    result = json.loads(
        tools["query_product_sales"].invoke(
            {
                "product_id": str(product_id),
                "date_from": start.isoformat(),
                "date_to": end.isoformat(),
                "include_trend": include_trend,
            }
        )
    )

    assert result["ok"] is True, result
    assert result["source"] == "sales.aggregate"
    # 脱敏契约：GMV/件数/订单以指数返回（GMV 1000 元、件数 100 件、订单 100 单 = 100）
    assert Decimal(result["data"]["units_index"]) == Decimal(units) * 100 / Decimal(100)
    assert Decimal(result["data"]["gmv_index"]) == revenue * 100 / Decimal(1000)
    assert Decimal(result["data"]["orders_index"]) == Decimal(int(has_sales)) * 100 / Decimal(100)
    aggregate_query.assert_called_once_with(
        session=session,
        owner_id=owner_id,
        product_id=product_id,
        date_from=start,
        date_to=end,
    )
    if include_trend and days <= 62:
        trend_query.assert_called_once_with(
            session=session,
            owner_id=owner_id,
            product_id=product_id,
            date_from=start,
            date_to=end,
        )
        assert result["trend"]["source"] == "sales.trend"
        assert result["trend"]["period"] == result["period"]
        assert result["trend"]["is_empty"] is (not has_sales)
        points = result["trend"]["data"]["points"]
        assert len(points) == len(trend.points)
        for got, expected in zip(points, trend.points, strict=True):
            assert got["business_date"] == expected.business_date.isoformat()
            assert Decimal(got["units_index"]) == (expected.units_sold or 0) * 100 / Decimal(100)
            assert Decimal(got["revenue_index"]) == (expected.revenue or 0) * 100 / Decimal(1000)
    else:
        trend_query.assert_not_called()
        assert "trend" not in result
        if include_trend:
            assert any("trend omitted" in note for note in result["notes"])
    assert guard.records[-1].status == "ok"
