"""真实 Service + 本地数据库：商品促销筛选、分页、窗口和跨用户权限。"""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import CheckConstraint, MetaData, event
from sqlmodel import Session, create_engine

from app.domains.analysis import query_service
from app.domains.analysis.agent_tools import ToolCallGuard, build_analysis_tools
from app.domains.analysis.query_schemas import QueryContext, QueryError, QueryErrorCode
from app.models import User
from app.models_ecommerce import (
    Platform,
    Product,
    Promotion,
    PromotionDiscountType,
    PromotionProduct,
    PromotionStatus,
    SourceType,
)

START = datetime(2026, 12, 10, tzinfo=UTC)
END = START + timedelta(days=7)


@pytest.fixture
def promotion_store():
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _record):
        connection.execute("PRAGMA foreign_keys=ON")

    metadata = MetaData()
    for model in (User, Product, Promotion, PromotionProduct):
        table = model.__table__.to_metadata(metadata)
        for constraint in list(table.constraints):
            if isinstance(constraint, CheckConstraint) and " ~ " in str(
                constraint.sqltext
            ):
                table.constraints.remove(constraint)
                table.append_constraint(CheckConstraint("length(currency)=3"))
    metadata.create_all(engine)
    owner, stranger = uuid4(), uuid4()
    with Session(engine) as session:
        session.add_all(
            [
                User(id=owner, email="owner@example.com", hashed_password="unused"),
                User(id=stranger, email="other@example.com", hashed_password="unused"),
            ]
        )
        session.flush()
        products = [
            Product(
                owner_id=user,
                sku=str(index),
                title="商品",
                platform=Platform.taobao,
                list_price=Decimal("100"),
                source_type=SourceType.demo,
                is_demo=True,
            )
            for index, user in enumerate((owner, owner, stranger))
        ]
        session.add_all(products)
        session.flush()
        for product, name, start, end in [
            (products[0], "目标促销一", START, END),
            (products[0], "目标促销二", START + timedelta(days=1), END),
            (products[0], "窗口以外", START - timedelta(days=10), START),
            (products[1], "同账号其他商品促销", START, END),
            (products[2], "其他账号促销", START, END),
        ]:
            promo = Promotion(
                owner_id=product.owner_id,
                name=name,
                status=PromotionStatus.active,
                discount_type=PromotionDiscountType.percent_off,
                discount_value=Decimal("90"),
                starts_at=start,
                ends_at=end,
                source_type=SourceType.demo,
                is_demo=True,
            )
            session.add(promo)
            session.flush()
            session.add(
                PromotionProduct(
                    owner_id=product.owner_id,
                    promotion_id=promo.id,
                    product_id=product.id,
                )
            )
        session.commit()
        yield session, owner, [p.id for p in products]
    engine.dispose()


def test_facade_filters_actual_product_links_and_preserves_pagination(promotion_store):
    session, owner, products = promotion_store
    page = query_service.promotions(
        session,
        QueryContext.for_owner(owner),
        product_id=products[0],
        start=START,
        end=END,
        limit=1,
    )
    assert page.source == "promotions.product"
    assert page.total == 2 and len(page.items) == 1 and page.truncated
    assert page.items[0].name == "目标促销一"
    assert any("重叠" in note for note in page.notes)
    assert page.period.start == START and page.period.end == END
    second = query_service.promotions(
        session,
        QueryContext.for_owner(owner),
        product_id=products[0],
        start=START,
        end=END,
        skip=1,
        limit=1,
    )
    assert second.items[0].name == "目标促销二"
    assert not second.truncated


def test_cross_owner_product_is_rejected_and_no_product_filter_keeps_old_behavior(
    promotion_store,
):
    session, owner, products = promotion_store
    with pytest.raises(QueryError) as exc:
        query_service.promotions(
            session,
            QueryContext.for_owner(owner),
            product_id=products[2],
            start=START,
            end=END,
        )
    assert exc.value.code == QueryErrorCode.not_found
    page = query_service.promotions(
        session, QueryContext.for_owner(owner), start=START, end=END
    )
    assert page.source == "promotions"
    assert {p.name for p in page.items} == {
        "目标促销一",
        "目标促销二",
        "同账号其他商品促销",
    }


def test_product_filter_is_exposed_by_existing_tool(promotion_store):
    session, owner, products = promotion_store
    guard = ToolCallGuard()
    tools = {
        t.name: t
        for t in build_analysis_tools(
            session=session, context=QueryContext.for_owner(owner), guard=guard
        )
    }
    assert "product_id" in tools["query_promotions"].args_schema.model_fields
    payload = json.loads(
        tools["query_promotions"].invoke(
            {
                "product_id": str(products[0]),
                "start": START.isoformat(),
                "end": END.isoformat(),
            }
        )
    )
    assert payload["ok"] and payload["source"] == "promotions.product"
    assert {item["name"] for item in payload["data"]["items"]} == {
        "目标促销一",
        "目标促销二",
    }
    denied = json.loads(
        tools["query_promotions"].invoke(
            {
                "product_id": str(products[2]),
                "start": START.isoformat(),
                "end": END.isoformat(),
            }
        )
    )
    assert denied["ok"] is False and denied["error"]["code"] == "not_found"


def test_product_promotions_require_a_window(promotion_store):
    session, owner, products = promotion_store
    with pytest.raises(QueryError) as exc:
        query_service.promotions(
            session, QueryContext.for_owner(owner), product_id=products[0]
        )
    assert exc.value.code == QueryErrorCode.invalid_argument


def test_truncated_upstream_does_not_claim_a_complete_result(
    promotion_store, monkeypatch
):
    from types import SimpleNamespace

    session, owner, products = promotion_store
    monkeypatch.setattr(
        query_service,
        "list_product_promotions",
        lambda **_kwargs: SimpleNamespace(truncated=True),
    )
    with pytest.raises(QueryError) as exc:
        query_service.promotions(
            session,
            QueryContext.for_owner(owner),
            product_id=products[0],
            start=START,
            end=END,
        )
    assert exc.value.code == QueryErrorCode.result_too_large


def test_blank_product_id_is_not_treated_as_a_shop_query(promotion_store):
    session, owner, _products = promotion_store
    tools = {
        t.name: t
        for t in build_analysis_tools(
            session=session,
            context=QueryContext.for_owner(owner),
            guard=ToolCallGuard(),
        )
    }
    result = json.loads(
        tools["query_promotions"].invoke(
            {
                "product_id": "",
                "start": START.isoformat(),
                "end": END.isoformat(),
            }
        )
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "invalid_argument"
