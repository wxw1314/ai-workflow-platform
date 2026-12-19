"""Task 3: MaskingService 与 ToolCallGuard 接入测试。"""

import json
import uuid

from sqlmodel import Session

from app.domains.analysis.agent_tools import ToolCallGuard, build_analysis_tools
from app.domains.analysis.masking import MaskingService
from app.domains.analysis.masking_policy import SKU_ALIAS_PATTERN
from app.domains.analysis.query_schemas import QueryContext
from app.models import User
from app.models_ecommerce import Platform, Product, ProductStatus, SourceType
from decimal import Decimal


def _owner(db: Session) -> User:
    user = User(
        email=f"masksvc-{uuid.uuid4().hex[:8]}@test.local",
        hashed_password="x",
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _product(db: Session, owner: User, sku: str = "SKU-1", list_price: str = "176") -> Product:
    p = Product(
        owner_id=owner.id,
        sku=sku,
        platform=Platform.taobao,
        title=f"商品{sku}",
        status=ProductStatus.active,
        list_price=Decimal(list_price),
        currency="CNY",
        source_type=SourceType.manual,
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    return p


def _tools(db: Session, owner: User, guard: ToolCallGuard | None = None):
    guard = guard or ToolCallGuard()
    masking = MaskingService(owner.id, db)
    guard.bind_masking(masking)
    tools = build_analysis_tools(
        session=db,
        context=QueryContext.for_owner(owner.id),
        guard=guard,
    )
    return {t.name: t for t in tools}, guard


def test_product_sku_is_aliased_in_model_output(db: Session) -> None:
    owner = _owner(db)
    _product(db, owner, sku="RAW-MASK-1", list_price="176")
    tools, guard = _tools(db, owner)
    result = json.loads(tools["query_products"].invoke({"limit": 5}))
    items = result["data"]["items"]
    assert items, "商品查询应有结果"
    skus = [i["sku"] for i in items]
    for sku in skus:
        assert SKU_ALIAS_PATTERN.fullmatch(sku), f"SKU 应为别名：{sku}"
    # raw_data 仍含真实 SKU
    record = guard.records[-1]
    raw_items = record.raw_data["items"]
    real_skus = {i["sku"] for i in raw_items}
    assert "RAW-MASK-1" in real_skus


def test_product_list_price_converted_to_index(db: Session) -> None:
    """标价 176 元 → 指数 200.00（88 元基数）。"""
    owner = _owner(db)
    _product(db, owner, sku="PRICE-IDX", list_price="176")
    tools, guard = _tools(db, owner)
    result = json.loads(tools["query_products"].invoke({"limit": 5}))
    items = result["data"]["items"]
    idx_item = next(i for i in items if i.get("list_price") == "200.00")
    assert idx_item is not None
    # raw_data 保留 176
    raw_item = next(i for i in guard.records[-1].raw_data["items"] if i.get("list_price") is not None)
    assert Decimal(str(raw_item["list_price"])) == Decimal("176")


def test_sales_aggregate_converted_to_indices(db: Session) -> None:
    """GMV 以 gmv_index 形式出现，不出现 total_revenue。"""
    owner = _owner(db)
    p = _product(db, owner)
    tools, guard = _tools(db, owner)
    result = json.loads(tools["query_product_sales"].invoke({
        "product_id": str(p.id),
        "date_from": "2026-11-01",
        "date_to": "2026-11-30",
    }))
    assert result["ok"] is True
    data = result["data"]
    assert "total_revenue" not in data, "total_revenue 不应出现在模型结果中"
    assert "gmv_index" in data, "应有 gmv_index"
    assert "units_index" in data
    assert "orders_index" in data


def test_guard_reveals_contain_alias_entries(db: Session) -> None:
    owner = _owner(db)
    _product(db, owner, sku="SKU-REVEAL")
    tools, guard = _tools(db, owner)
    tools["query_products"].invoke({"limit": 5})
    alias_reveals = [r for r in guard.reveals if r.kind == "alias"]
    assert alias_reveals, "guard.reveals 应包含 alias 条目"
    assert alias_reveals[0].sku == "SKU-REVEAL"
    assert SKU_ALIAS_PATTERN.fullmatch(alias_reveals[0].alias)


# --- Task 4: 库存健康度与促销折扣 ---

from datetime import UTC, datetime, timedelta

from app.models_ecommerce import (
    InventorySnapshot,
    Promotion,
    PromotionDiscountType,
    PromotionProduct,
    PromotionStatus,
)


def _snapshot(db: Session, owner: User, product: Product, when: datetime, qty: int | None) -> None:
    db.add(
        InventorySnapshot(
            owner_id=owner.id,
            product_id=product.id,
            observed_at=when,
            quantity_on_hand=qty,
            source_type=SourceType.manual,
        )
    )
    db.commit()


def _promo(
    db: Session,
    owner: User,
    *,
    discount_type: PromotionDiscountType,
    value: str,
    product: Product | None = None,
) -> Promotion:
    now = datetime(2026, 11, 1, tzinfo=UTC)
    promo = Promotion(
        owner_id=owner.id,
        name="双十一活动",
        status=PromotionStatus.active,
        discount_type=discount_type,
        discount_value=Decimal(value),
        starts_at=now,
        ends_at=now + timedelta(days=10),
        description="满减说明",
        source_type=SourceType.manual,
    )
    db.add(promo)
    db.commit()
    db.refresh(promo)
    if product is not None:
        db.add(PromotionProduct(owner_id=owner.id, promotion_id=promo.id, product_id=product.id))
        db.commit()
    return promo


def test_inventory_zero_stock_is_out_of_stock(db: Session) -> None:
    owner = _owner(db)
    p = _product(db, owner)
    _snapshot(db, owner, p, datetime(2026, 11, 10, tzinfo=UTC), 0)
    tools, _ = _tools(db, owner)
    result = json.loads(tools["query_inventory"].invoke({
        "product_id": str(p.id),
        "as_of": "2026-11-10T12:00:00+00:00",
    }))
    data = result["data"]
    assert data["health_tier"] == "out_of_stock"
    assert "quantity_on_hand" not in data
    assert "last_known_quantity" not in data


def test_inventory_no_snapshot_is_unknown(db: Session) -> None:
    owner = _owner(db)
    p = _product(db, owner)
    tools, _ = _tools(db, owner)
    result = json.loads(tools["query_inventory"].invoke({"product_id": str(p.id)}))
    assert result["data"]["health_tier"] == "unknown"
    assert "quantity_on_hand" not in result["data"]


def test_inventory_history_masked_in_nested_payload(db: Session) -> None:
    owner = _owner(db)
    p = _product(db, owner)
    _snapshot(db, owner, p, datetime(2026, 11, 10, tzinfo=UTC), 0)
    tools, _ = _tools(db, owner)
    result = json.loads(tools["query_inventory"].invoke({
        "product_id": str(p.id),
        "include_history": True,
        "start": "2026-11-01T00:00:00+00:00",
        "end": "2026-11-15T00:00:00+00:00",
    }))
    history_items = result["history"]["data"]["items"]
    assert history_items
    assert history_items[0]["health_tier"] == "out_of_stock"
    assert "quantity_on_hand" not in history_items[0]


def test_promotion_percent_off_masked_to_discount_tier(db: Session) -> None:
    owner = _owner(db)
    p = _product(db, owner, list_price="100")
    _promo(db, owner, discount_type=PromotionDiscountType.percent_off, value="85", product=p)
    tools, _ = _tools(db, owner)
    result = json.loads(tools["query_promotions"].invoke({
        "start": "2026-11-01T00:00:00+00:00",
        "end": "2026-11-15T00:00:00+00:00",
    }))
    item = result["data"]["items"][0]
    assert "discount_value" not in item
    assert "description" not in item
    # 85 折 = 15% 让利 → medium
    assert item["discount_tier"] == "medium"


def test_promotion_amount_off_without_list_price_is_unknown(db: Session) -> None:
    owner = _owner(db)
    _promo(db, owner, discount_type=PromotionDiscountType.amount_off, value="20")
    tools, _ = _tools(db, owner)
    result = json.loads(tools["query_promotions"].invoke({
        "start": "2026-11-01T00:00:00+00:00",
        "end": "2026-11-15T00:00:00+00:00",
    }))
    assert result["data"]["items"][0]["discount_tier"] == "unknown"
    assert "discount_value" not in result["data"]["items"][0]
