"""EC-032 经营分析只读 LangChain Tools 测试。

覆盖：白名单与工具描述、强类型参数与边界、身份参数不可注入、跨租户隔离、
结果信封、结构化失败返回、重复调用复用、调用次数与时长上限、结果截断、
可观测记录，以及工具模块只读性静态检查。
"""

import json
import uuid
from collections.abc import Generator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlmodel import Session

from app import crud
from app.domains.analysis.agent_tools import (
    ANALYSIS_TOOL_NAMES,
    MAX_TOOL_LIMIT,
    MAX_TOOL_RESULT_CHARS,
    ToolCallGuard,
    build_analysis_tools,
)
from app.domains.analysis.masking_policy import SKU_ALIAS_PATTERN
from app.domains.analysis.query_schemas import QueryContext, SessionTarget
from app.models import User, UserCreate
from app.models_ecommerce import (
    Competitor,
    CompetitorProduct,
    CompetitorStatus,
    Platform,
    Product,
    ProductStatus,
    SourceType,
)

AGENT_TOOLS_FILE = (
    Path(__file__).parents[2] / "app" / "domains" / "analysis" / "agent_tools.py"
)


@pytest.fixture()
def two_owners(db: Session) -> Generator[tuple[User, User]]:
    """两个独立账号，用于跨租户隔离断言；结束后清理测试用户。"""
    users = [
        crud.create_user(
            session=db,
            user_create=UserCreate(
                email=f"ec032-{i}-{uuid.uuid4().hex[:8]}@example.com",
                password="password12345",
            ),
        )
        for i in range(2)
    ]
    ids = [u.id for u in users]
    yield users[0], users[1]
    db.rollback()
    for uid in ids:
        db.execute(text('DELETE FROM "user" WHERE id = :uid'), {"uid": uid})
    db.commit()


@pytest.fixture()
def owner(two_owners) -> User:
    return two_owners[0]


def make_product(db: Session, owner: User, sku: str = "SKU-1", category: str | None = None, list_price: str | None = None) -> Product:
    product = Product(
        owner_id=owner.id,
        sku=sku,
        platform=Platform.taobao,
        title=f"商品{sku}",
        status=ProductStatus.active,
        category=category,
        list_price=Decimal(list_price) if list_price is not None else None,
        source_type=SourceType.manual,
    )
    db.add(product)
    db.commit()
    db.refresh(product)
    return product


def make_competitor_product(db: Session, owner: User) -> CompetitorProduct:
    competitor = Competitor(
        owner_id=owner.id,
        name=f"竞品-{uuid.uuid4().hex[:6]}",
        platform=Platform.tmall,
        status=CompetitorStatus.active,
        source_type=SourceType.manual,
    )
    db.add(competitor)
    db.commit()
    db.refresh(competitor)
    item = CompetitorProduct(
        owner_id=owner.id,
        competitor_id=competitor.id,
        external_id=f"EXT-{uuid.uuid4().hex[:6]}",
        display_name="竞品商品",
        status=CompetitorStatus.active,
        source_type=SourceType.manual,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


def tools_for(db: Session, owner: User, guard: ToolCallGuard | None = None):
    """构造当前账号的工具集合，返回 {工具名: 工具}，便于按名调用。"""
    tools = build_analysis_tools(
        session=db,
        context=QueryContext.for_owner(owner.id),
        guard=guard,
    )
    return {item.name: item for item in tools}


def payload_of(result: str) -> dict:
    """工具统一返回 JSON 字符串，这里解析成字典断言。"""
    return json.loads(result)


# --- 注册、描述与参数契约 ---------------------------------------------------


def test_tools_registered_in_fixed_whitelist(db: Session, owner: User) -> None:
    """注册的工具名与白名单完全一致，且每个工具都有中文描述。"""
    tools = tools_for(db, owner)
    assert tuple(tools) == ANALYSIS_TOOL_NAMES
    assert len(set(ANALYSIS_TOOL_NAMES)) == len(ANALYSIS_TOOL_NAMES) == 11
    for name, item in tools.items():
        assert item.description and len(item.description.strip()) >= 10, name
        assert item.args_schema is not None


def test_tools_are_compatible_with_tool_node(db: Session, owner: User) -> None:
    """工具可直接交给现有 LangGraph ToolNode，供 EC-035 复用同一运行机制。"""
    from langgraph.prebuilt import ToolNode

    node = ToolNode(list(tools_for(db, owner).values()))
    registered = {getattr(item, "name", None) for item in node.tools_by_name.values()}
    assert registered == set(ANALYSIS_TOOL_NAMES)


def test_tools_reject_identity_parameters(db: Session, owner: User) -> None:
    """工具参数中不存在 user_id / owner_id / tenant_id，模型无法指定身份。"""
    forbidden = {"user_id", "owner_id", "tenant_id"}
    for name, item in tools_for(db, owner).items():
        schema = item.args_schema.model_json_schema()
        properties = set(schema.get("properties", {}))
        assert not (properties & forbidden), (
            f"{name} exposes identity params: {properties}"
        )


def test_tool_schema_enforces_limits(db: Session, owner: User) -> None:
    """分页参数有有限范围：limit 上限为 MAX_TOOL_LIMIT，skip 不允许负数。"""
    tools = tools_for(db, owner)
    schema = tools["query_products"].args_schema.model_json_schema()
    limit_schema = schema["properties"]["limit"]
    assert limit_schema["maximum"] == MAX_TOOL_LIMIT
    assert limit_schema["minimum"] == 1
    assert schema["properties"]["skip"]["minimum"] == 0

    with pytest.raises(ValidationError):
        tools["query_products"].invoke({"limit": MAX_TOOL_LIMIT + 1})
    with pytest.raises(ValidationError):
        tools["query_products"].invoke({"skip": -1})


def test_tool_args_descriptions_are_present(db: Session, owner: User) -> None:
    """每个参数都有说明，模型才能正确选择参数。"""
    for name, item in tools_for(db, owner).items():
        schema = item.args_schema.model_json_schema()
        for prop, spec in schema.get("properties", {}).items():
            assert spec.get("description"), f"{name}.{prop} lacks description"


# --- 正常查询与结果信封 -----------------------------------------------------


def test_query_products_returns_standard_envelope(db: Session, owner: User) -> None:
    """商品查询返回统一信封：来源、时段、缺失字段、说明、分页信息齐全。"""
    make_product(db, owner, "A")
    make_product(db, owner, "B")
    result = payload_of(tools_for(db, owner)["query_products"].invoke({}))

    assert result["ok"] is True
    assert result["tool"] == "query_products"
    assert result["source"] == "products"
    assert result["period"] is None
    assert result["is_empty"] is False
    assert result["missing_fields"] == []
    assert result["notes"] == []
    assert result["data"]["total"] == 2
    assert len(result["data"]["items"]) == 2
    assert result["data"]["truncated"] is False
    assert result["duration_ms"] >= 0


def test_query_products_empty_is_explicit(db: Session, owner: User) -> None:
    """没有商品时返回空结果和说明，不返回 null，也不补造数据。"""
    result = payload_of(tools_for(db, owner)["query_products"].invoke({}))
    assert result["ok"] is True
    assert result["is_empty"] is True
    assert result["data"]["items"] == []
    assert result["notes"], "空结果必须带说明"


def test_query_products_isolates_tenants(db: Session, two_owners) -> None:
    """只返回当前账号的商品，其他账号数据不可见。"""
    user_a, user_b = two_owners
    make_product(db, user_a, "A1")
    make_product(db, user_b, "B1")
    result = payload_of(tools_for(db, user_b)["query_products"].invoke({}))
    assert result["data"]["total"] == 1
    items = result["data"]["items"]
    assert [item["title"] for item in items] == ["商品B1"]
    assert SKU_ALIAS_PATTERN.fullmatch(items[0]["sku"])


def test_query_products_isolates_tenants(db: Session, two_owners) -> None:
    """只返回当前账号的商品，其他账号数据不可见。"""
    user_a, user_b = two_owners
    make_product(db, user_a, "A1")
    make_product(db, user_b, "B1")
    result = payload_of(tools_for(db, user_b)["query_products"].invoke({}))
    assert result["data"]["total"] == 1
    items = result["data"]["items"]
    assert [item["title"] for item in items] == ["商品B1"]
    assert SKU_ALIAS_PATTERN.fullmatch(items[0]["sku"])


def test_query_products_category_filter(db: Session, owner: User) -> None:
    """category 参数只返回该品类的商品，其他品类不可见。"""
    make_product(db, owner, "CLOTHING-1", category="服装")
    make_product(db, owner, "CLOTHING-2", category="服装")
    make_product(db, owner, "FOOD-1", category="食品")
    result = payload_of(
        tools_for(db, owner)["query_products"].invoke({"category": "服装"})
    )
    assert result["data"]["total"] == 2
    items = result["data"]["items"]
    assert {item["title"] for item in items} == {"商品CLOTHING-1", "商品CLOTHING-2"}
    assert all(SKU_ALIAS_PATTERN.fullmatch(item["sku"]) for item in items)


def test_query_products_category_no_match_is_explicit(db: Session, owner: User) -> None:
    """品类过滤无结果时返回空列表和说明，不报错。"""
    make_product(db, owner, "FOOD-1", category="食品")
    result = payload_of(
        tools_for(db, owner)["query_products"].invoke({"category": "电子"})
    )
    assert result["data"]["total"] == 0
    assert result["data"]["items"] == []
    assert result["notes"], "空品类结果必须带说明"


def test_query_products_category_in_schema(db: Session, owner: User) -> None:
    """schema 中存在 category 参数，模型能发现并使用。"""
    schema = tools_for(db, owner)["query_products"].args_schema.model_json_schema()
    assert "category" in schema["properties"]
    assert schema["properties"]["category"].get("description")


def test_query_products_max_price_filter(db: Session, owner: User) -> None:
    """max_price 只返回标价 <= 上限的商品。"""
    make_product(db, owner, "CHEAP-1", list_price="39.90")
    make_product(db, owner, "CHEAP-2", list_price="49.00")
    make_product(db, owner, "EXPENSIVE", list_price="149.00")
    result = payload_of(
        tools_for(db, owner)["query_products"].invoke({"max_price": 50.0})
    )
    titles = {item["title"] for item in result["data"]["items"]}
    assert titles == {"商品CHEAP-1", "商品CHEAP-2"}
    assert result["data"]["total"] == 2


def test_query_products_min_price_filter(db: Session, owner: User) -> None:
    """min_price 只返回标价 >= 下限的商品。"""
    make_product(db, owner, "CHEAP", list_price="39.90")
    make_product(db, owner, "EXPENSIVE-1", list_price="149.00")
    make_product(db, owner, "EXPENSIVE-2", list_price="999.00")
    result = payload_of(
        tools_for(db, owner)["query_products"].invoke({"min_price": 100.0})
    )
    titles = {item["title"] for item in result["data"]["items"]}
    assert titles == {"商品EXPENSIVE-1", "商品EXPENSIVE-2"}


def test_query_products_platform_and_max_price_combined(db: Session, owner: User) -> None:
    """platform + max_price 组合过滤：找淘宝平台价格低于 50 的商品。"""
    taobao_cheap = Product(
        owner_id=owner.id, sku="TB-CHEAP", platform=Platform.taobao,
        title="淘宝便宜货", status=ProductStatus.active,
        list_price=Decimal("39.90"), source_type=SourceType.manual,
    )
    jd_cheap = Product(
        owner_id=owner.id, sku="JD-CHEAP", platform=Platform.jd,
        title="京东便宜货", status=ProductStatus.active,
        list_price=Decimal("30.00"), source_type=SourceType.manual,
    )
    taobao_exp = Product(
        owner_id=owner.id, sku="TB-EXP", platform=Platform.taobao,
        title="淘宝贵货", status=ProductStatus.active,
        list_price=Decimal("299.00"), source_type=SourceType.manual,
    )
    for p in (taobao_cheap, jd_cheap, taobao_exp):
        db.add(p)
    db.commit()
    result = payload_of(
        tools_for(db, owner)["query_products"].invoke(
            {"platform": "taobao", "max_price": 50.0}
        )
    )
    titles = {item["title"] for item in result["data"]["items"]}
    assert titles == {"淘宝便宜货"}


def test_query_products_price_schema_params(db: Session, owner: User) -> None:
    """schema 中存在 min_price / max_price 参数且有说明。"""
    schema = tools_for(db, owner)["query_products"].args_schema.model_json_schema()
    for param in ("min_price", "max_price"):
        assert param in schema["properties"], f"missing {param} in schema"
        assert schema["properties"][param].get("description"), f"{param} lacks description"


# --- 跨商品销售排名 -----------------------------------------------------------


def _seed_ranked_sales(db: Session, owner: User) -> dict[str, str]:
    """造三个带订单的商品：A 销售额最高，B 销量最多，C 无订单。

    返回 sku -> product_id 映射，供断言使用。
    """
    from app.domains.sales.schemas import OrderImport, OrderItemImport
    from app.domains.sales.service import import_orders

    products = {
        "A": make_product(db, owner, "RANK-A"),
        "B": make_product(db, owner, "RANK-B"),
        "C": make_product(db, owner, "RANK-C"),
    }
    ordered_at = datetime(2026, 11, 2, 8, 0, tzinfo=UTC)

    def _order(order_no: str, sku: str, qty: int, unit_price: str) -> OrderImport:
        return OrderImport(
            order_no=order_no,
            platform=Platform.taobao,
            status="paid",
            ordered_at=ordered_at,
            total_amount=Decimal(str(qty * float(unit_price))),
            items=[
                OrderItemImport(
                    product_sku=sku,
                    quantity=qty,
                    unit_price=Decimal(unit_price),
                    line_amount=Decimal(str(qty * float(unit_price))),
                )
            ],
        )

    # A：1 单 3 件 × 100 = 300；B：3 单各 2 件 × 40 = 240、销量 6
    for no, (sku, qty, price) in {
        "O-RANK-A1": ("RANK-A", 3, "100.00"),
        "O-RANK-B1": ("RANK-B", 2, "40.00"),
        "O-RANK-B2": ("RANK-B", 2, "40.00"),
        "O-RANK-B3": ("RANK-B", 2, "40.00"),
    }.items():
        report = import_orders(
            session=db,
            owner_id=owner.id,
            orders=[_order(no, sku, qty, price)],
        )
        assert not report.rejected, f"order {no} rejected: {report.rejected}"

    return {sku: str(p.id) for sku, p in products.items()}


def test_rank_products_by_sales_top_revenue(db: Session, owner: User) -> None:
    """按销售额 Top 排名：一次调用返回全商品排名，A 第一。

    排名使用商品 ID 标识；SKU 为别名，聚合值为指数：
    300 元 → GMV 指数 30.00，3 件 → 销量指数 3.00。
    """
    ids = _seed_ranked_sales(db, owner)
    result = payload_of(
        tools_for(db, owner)["rank_products_by_sales"].invoke(
            {"date_from": "2026-11-01", "date_to": "2026-11-30"}
        )
    )
    items = result["data"]["items"]
    assert result["ok"] is True
    assert result["source"] == "sales.rank"
    ranked_ids = [i["product_id"] for i in items]
    assert ranked_ids[0] == ids["A"]
    assert ids["C"] not in ranked_ids, "无销售商品不应出现在排名中"
    assert all(SKU_ALIAS_PATTERN.fullmatch(i["sku"]) for i in items)
    assert "total_revenue" not in items[0]
    assert "total_units_sold" not in items[0]
    assert items[0]["gmv_index"] == "30.00"
    assert items[0]["units_index"] == "3.00"


def test_rank_products_by_sales_top_units(db: Session, owner: User) -> None:
    """按销量排序：B 销量 6 最高，销量以指数形式返回（6 件 → 6.00）。"""
    ids = _seed_ranked_sales(db, owner)
    result = payload_of(
        tools_for(db, owner)["rank_products_by_sales"].invoke(
            {
                "date_from": "2026-11-01",
                "date_to": "2026-11-30",
                "sort_by": "units",
            }
        )
    )
    items = result["data"]["items"]
    assert items[0]["product_id"] == ids["B"]
    assert items[0]["units_index"] == "6.00"


def test_rank_products_by_sales_empty_period_is_explicit(
    db: Session, owner: User
) -> None:
    """无销售区间返回空列表和说明，不编造排名。"""
    make_product(db, owner, "RANK-C")
    result = payload_of(
        tools_for(db, owner)["rank_products_by_sales"].invoke(
            {"date_from": "2026-01-01", "date_to": "2026-01-31"}
        )
    )
    assert result["data"]["items"] == []
    assert result["notes"], "空排名必须带说明"


def test_rank_products_by_sales_is_in_whitelist_and_schema(
    db: Session, owner: User
) -> None:
    """工具在白名单中，schema 参数齐全，模型能发现。"""
    from app.domains.analysis.agent_tools import ANALYSIS_TOOL_NAMES

    assert "rank_products_by_sales" in ANALYSIS_TOOL_NAMES
    schema = (
        tools_for(db, owner)["rank_products_by_sales"]
        .args_schema.model_json_schema()
    )
    for param in ("date_from", "date_to", "sort_by", "sort_order", "limit"):
        assert param in schema["properties"], f"missing {param}"
        assert schema["properties"][param].get("description"), f"{param} lacks description"
    enum_values = set(schema["properties"]["sort_by"].get("enum", []))
    assert enum_values == {"revenue", "units", "orders"}



    """销售查询返回聚合值和业务日时段（UTC 半开区间）。"""
    product = make_product(db, owner)
    result = payload_of(
        tools_for(db, owner)["query_product_sales"].invoke(
            {
                "product_id": str(product.id),
                "date_from": "2026-11-01",
                "date_to": "2026-11-03",
            }
        )
    )
    assert result["ok"] is True
    assert result["source"] == "sales.aggregate"
    assert result["data"]["product_id"] == str(product.id)
    assert result["data"]["days_in_range"] == 3
    assert result["period"]["granularity"] == "day"
    assert result["period"]["end"] > result["period"]["start"]


def test_compare_sales_periods_computes_change_without_orders(
    db: Session, owner: User
) -> None:
    """双期对比走 EC-031 门面；无订单时变化率是 not_computable，不输出无穷大。"""
    product = make_product(db, owner)
    result = payload_of(
        tools_for(db, owner)["compare_sales_periods"].invoke(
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
    assert result["source"] == "sales.compare"
    assert result["data"]["revenue_change"]["status"] == "not_computable"
    assert result["data"]["revenue_change"]["change_tier"] == "unknown"
    assert "value" not in result["data"]["revenue_change"]


def test_query_competitors_returns_products_for_given_competitor(
    db: Session, owner: User
) -> None:
    """给定竞品 id 时返回其竞品商品，供后续快照与比价工具使用。"""
    competitor_product = make_competitor_product(db, owner)
    result = payload_of(
        tools_for(db, owner)["query_competitors"].invoke(
            {"competitor_id": str(competitor_product.competitor_id)}
        )
    )
    assert result["ok"] is True
    assert result["source"] == "competitors.products"
    assert result["data"]["total"] == 1
    assert result["data"]["items"][0]["id"] == str(competitor_product.id)


# --- 会话对象绑定校验 -------------------------------------------------------


def _bound_tools(db: Session, owner: User, target: SessionTarget):
    guard = ToolCallGuard(target=target)
    return tools_for(db, owner, guard=guard)


@pytest.mark.parametrize(
    "tool_name,args",
    [
        (
            "rank_products_by_sales",
            {"date_from": "2026-01-01", "date_to": "2026-01-31"},
        ),
        ("query_products", {}),
        (
            "query_product_sales",
            {
                "product_id": str(uuid.uuid4()),
                "date_from": "2026-01-01",
                "date_to": "2026-01-31",
            },
        ),
        ("query_promotions", {"product_id": str(uuid.uuid4())}),
        ("query_competitors", {}),
    ],
)
def test_bound_product_session_rejects_global_and_other_target(
    db: Session, owner: User, tool_name: str, args: dict
) -> None:
    product = make_product(db, owner, "SKU-BIND-1")
    tools = _bound_tools(
        db, owner, SessionTarget(kind="product", id=product.id)
    )
    payload = payload_of(tools[tool_name].invoke(args))
    assert payload["ok"] is False
    assert payload["error"]["code"] == "session_target_mismatch"


def test_bound_product_session_allows_same_target_queries(
    db: Session, owner: User
) -> None:
    product = make_product(db, owner, "SKU-BIND-2")
    tools = _bound_tools(db, owner, SessionTarget(kind="product", id=product.id))
    sales = payload_of(
        tools["query_product_sales"].invoke(
            {
                "product_id": str(product.id),
                "date_from": "2026-01-01",
                "date_to": "2026-01-31",
            }
        )
    )
    assert sales["ok"] is True
    listed = payload_of(tools["query_products"].invoke({"product_id": str(product.id)}))
    assert listed["ok"] is True
    assert listed["data"]["total"] == 1
    assert listed["data"]["items"][0]["id"] == str(product.id)


def test_bound_product_query_products_by_title_filters_to_target(
    db: Session, owner: User
) -> None:
    target = make_product(db, owner, "SKU-BIND-3")
    make_product(db, owner, "SKU-BIND-4")
    tools = _bound_tools(db, owner, SessionTarget(kind="product", id=target.id))
    payload = payload_of(tools["query_products"].invoke({"title": "商品SKU-BIND"}))
    assert payload["ok"] is True
    assert [item["id"] for item in payload["data"]["items"]] == [str(target.id)]


def test_bound_competitor_product_session_allows_own_snapshots(
    db: Session, owner: User
) -> None:
    item = make_competitor_product(db, owner)
    tools = _bound_tools(
        db,
        owner,
        SessionTarget(kind="competitor_product", id=item.id),
    )
    snapshots = payload_of(
        tools["query_competitor_snapshots"].invoke(
            {
                "competitor_product_id": str(item.id),
                "start": "2026-01-01T00:00:00Z",
                "end": "2026-01-31T00:00:00Z",
            }
        )
    )
    assert snapshots["ok"] is True
    assert snapshots["source"] == "competitors.snapshots"

    rejected = payload_of(
        tools["query_product_sales"].invoke(
            {
                "product_id": str(uuid.uuid4()),
                "date_from": "2026-01-01",
                "date_to": "2026-01-31",
            }
        )
    )
    assert rejected["ok"] is False
    assert rejected["error"]["code"] == "session_target_mismatch"


def test_unbound_guard_keeps_global_queries(db: Session, owner: User) -> None:
    make_product(db, owner, "SKU-UNBOUND-1")
    payload = payload_of(tools_for(db, owner)["query_products"].invoke({}))
    assert payload["ok"] is True
    assert payload["data"]["total"] >= 1


# --- 失败返回与越权 ---------------------------------------------------------


def test_invalid_uuid_returns_invalid_argument(db: Session, owner: User) -> None:
    """非法 ID 不抛异常，返回可重试的参数错误。"""
    result = payload_of(
        tools_for(db, owner)["query_product_sales"].invoke(
            {
                "product_id": "not-a-uuid",
                "date_from": "2026-11-01",
                "date_to": "2026-11-02",
            }
        )
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "invalid_argument"
    assert result["error"]["retryable"] is True
    assert result["hint"]


def test_reversed_date_range_returns_invalid_range(db: Session, owner: User) -> None:
    """起止颠倒时返回 invalid_range，并提示修正时间范围。"""
    product = make_product(db, owner)
    result = payload_of(
        tools_for(db, owner)["query_product_sales"].invoke(
            {
                "product_id": str(product.id),
                "date_from": "2026-11-05",
                "date_to": "2026-11-01",
            }
        )
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "invalid_range"
    assert result["error"]["retryable"] is True


def test_range_over_366_days_is_rejected(db: Session, owner: User) -> None:
    """超过 366 天的查询被拒绝，避免一次拉取过大数据。"""
    product = make_product(db, owner)
    result = payload_of(
        tools_for(db, owner)["query_product_sales"].invoke(
            {
                "product_id": str(product.id),
                "date_from": "2025-01-01",
                "date_to": "2026-12-01",
            }
        )
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "invalid_range"


def test_cross_tenant_product_returns_not_found(db: Session, two_owners) -> None:
    """其他账号的商品统一返回 not_found，不泄露对象是否存在。"""
    user_a, user_b = two_owners
    product_a = make_product(db, user_a, "A1")
    result = payload_of(
        tools_for(db, user_b)["query_product_sales"].invoke(
            {
                "product_id": str(product_a.id),
                "date_from": "2026-11-01",
                "date_to": "2026-11-02",
            }
        )
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "not_found"
    assert result["error"]["retryable"] is False
    assert "data" not in result


def test_compare_competitor_prices_requires_single_target(
    db: Session, owner: User
) -> None:
    """比价工具必须二选一传 product_id 或 competitor_product_id。"""
    tool = tools_for(db, owner)["compare_competitor_prices"]
    empty = payload_of(tool.invoke({}))
    assert empty["ok"] is False
    assert empty["error"]["code"] == "invalid_argument"

    both = payload_of(
        tool.invoke(
            {
                "product_id": str(uuid.uuid4()),
                "competitor_product_id": str(uuid.uuid4()),
            }
        )
    )
    assert both["ok"] is False
    assert both["error"]["code"] == "invalid_argument"


def test_inventory_history_requires_window(db: Session, owner: User) -> None:
    """请求历史但没有时间窗口时返回参数错误，而不是返回空历史。"""
    product = make_product(db, owner)
    result = payload_of(
        tools_for(db, owner)["query_inventory"].invoke(
            {"product_id": str(product.id), "include_history": True}
        )
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "invalid_argument"


# --- 保卫逻辑：次数、时长、重复调用、异常与截断 -----------------------------


def test_call_limit_rejects_after_budget() -> None:
    """超过调用次数上限后拒绝执行，并提示改为总结已有结果。"""
    guard = ToolCallGuard(max_calls=2)
    for _ in range(2):
        guard.invoke(
            "query_products", {}, lambda: {"source": "products", "data": {"items": []}}
        )
    result = payload_of(
        guard.invoke("query_products", {"skip": 1}, lambda: {"source": "products"})
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "tool_call_limit"
    assert guard.records[-1].status == "rejected"


def test_time_budget_rejects_slow_tool_execution() -> None:
    """工具实际执行累计超预算后拒绝继续查询，避免整轮分析被拖死。

    预算只计算工具执行耗时，不包含两次调用之间的模型推理空闲时间。
    """
    now = [0.0]

    def slow_operation() -> dict:
        now[0] += 2.0  # 本次工具执行耗时 2 秒
        return {"source": "products"}

    guard = ToolCallGuard(max_seconds=1.0, clock=lambda: now[0])
    # 预算在调用前检查：第一次允许执行，累计 2 秒；第二次被拒绝。
    first = payload_of(guard.invoke("query_products", {"a": 1}, slow_operation))
    second = payload_of(guard.invoke("query_products", {"a": 2}, slow_operation))

    assert first["ok"] is True
    assert second["ok"] is False
    assert second["error"]["code"] == "tool_time_budget"


def test_llm_idle_time_does_not_consume_tool_budget() -> None:
    """模型推理的空闲时间不计入工具执行预算。

    回归：此前预算按 guard 创建后的墙钟计时，慢模型每轮推理耗掉 30 秒，
    导致后续所有工具调用被误判为超预算而拒绝。
    """
    now = [0.0]
    guard = ToolCallGuard(max_seconds=1.0, clock=lambda: now[0])

    # 模拟模型思考 60 秒（时钟推进，但没有工具在执行）
    now[0] = 60.0

    result = payload_of(
        guard.invoke("query_products", {}, lambda: {"source": "products"})
    )
    assert result["ok"] is True, "工具执行本身很快，不应因模型空闲时间被拒绝"


def test_repeated_call_reuses_cached_result() -> None:
    """相同参数的重复调用命中缓存，不再执行底层查询。"""
    calls = {"count": 0}

    def operation() -> dict:
        calls["count"] += 1
        return {"source": "products", "data": {"items": [], "total": 0}}

    guard = ToolCallGuard()
    first = payload_of(guard.invoke("query_products", {"limit": 10}, operation))
    second = payload_of(guard.invoke("query_products", {"limit": 10}, operation))

    assert calls["count"] == 1
    assert first["data"] == second["data"]
    assert second["repeat"]["count"] == 2
    assert guard.records[-1].status == "repeated"


def test_unexpected_exception_is_not_leaked() -> None:
    """内部异常只记录日志，返回稳定错误码，不向模型暴露异常内容。"""

    def broken() -> dict:
        raise RuntimeError("secret db detail: connection to 10.0.0.1 failed")

    result = payload_of(ToolCallGuard().invoke("query_products", {}, broken))
    assert result["ok"] is False
    assert result["error"]["code"] == "internal_error"
    assert result["error"]["retryable"] is False
    text_of_result = json.dumps(result, ensure_ascii=False)
    assert "secret db detail" not in text_of_result
    assert "10.0.0.1" not in text_of_result


def test_oversized_result_is_truncated_with_note() -> None:
    """结果超过字符上限时按条目截断，并显式标注，保留 total 供分页。"""
    items = [{"id": str(uuid.uuid4()), "title": "x" * 200} for _ in range(200)]

    result_text = ToolCallGuard().invoke(
        "query_products",
        {},
        lambda: {"source": "products", "data": {"items": items, "total": 200}},
    )
    result = json.loads(result_text)

    assert result["ok"] is True
    assert len(result_text) <= MAX_TOOL_RESULT_CHARS
    assert result["data"]["total"] == 200
    assert result["data"]["truncated"] is True
    assert len(result["data"]["items"]) < 200
    assert any("截断" in note for note in result["notes"])


def test_guard_records_are_observable(db: Session, owner: User) -> None:
    """每次工具调用都留下可观测记录，包含工具名、状态、耗时与参数字段。"""
    guard = ToolCallGuard()
    tool = tools_for(db, owner, guard)["query_products"]
    tool.invoke({"limit": 5})

    assert guard.call_count == 1
    record = guard.records[0]
    assert record.tool == "query_products"
    assert record.status == "ok"
    assert record.duration_ms >= 0
    assert record.arguments["limit"] == 5


def test_guard_record_raw_data_preserves_original_values(db: Session, owner: User) -> None:
    """ToolCallRecord.raw_data 保存脱敏前的原始数值，前端数据展示用。

    record.result（LLM 看到的）中价格为脱敏后的价格指数；
    record.raw_data 中价格保持原始数值，前端从此取值展示。
    """
    # 创建一件标价 176 元的商品（176 ÷ 88 × 100 = 200.00，脱敏后应为 "200.00"）
    make_product(db, owner, sku="RAW-1", list_price="176")

    guard = ToolCallGuard()
    tools_for(db, owner, guard)["query_products"].invoke({"limit": 5})

    assert guard.call_count == 1
    record = guard.records[0]
    assert record.status == "ok"

    # raw_data 中保留原始数值
    assert record.raw_data is not None
    raw_items = record.raw_data.get("items", [])
    raw_prices = [item.get("list_price") for item in raw_items if item.get("sku") == "RAW-1"]
    assert raw_prices, "raw_data 中应包含 RAW-1 的原始价格"
    assert Decimal(str(raw_prices[0])) == Decimal("176"), f"原始价格应为 176，实际为 {raw_prices[0]}"

    # record.result（LLM 看到的）中 SKU 为别名、价格为脱敏后的价格指数
    result_obj = json.loads(record.result)
    masked_items = result_obj.get("data", {}).get("items", [])
    masked_entries = [
        (item.get("sku"), item.get("list_price"))
        for item in masked_items
        if item.get("title") == "商品RAW-1"
    ]
    assert masked_entries, "脱敏后的结果中应包含商品RAW-1"
    masked_sku, masked_price = masked_entries[0]
    assert SKU_ALIAS_PATTERN.fullmatch(masked_sku), f"SKU 应为别名，实际为 {masked_sku}"
    assert masked_sku != "RAW-1"
    assert masked_price == "200.00", f"脱敏后价格指数应为 200.00，实际为 {masked_price}"


# --- 只读性静态检查 ---------------------------------------------------------


def test_tools_module_is_read_only() -> None:
    """工具模块不得提交事务、写库或执行裸 SQL / 任意代码。"""
    source = AGENT_TOOLS_FILE.read_text(encoding="utf-8")
    forbidden = (
        ".commit(",
        ".add(",
        ".delete(",
        ".execute(",
        "text(",
        "subprocess",
        "os.system",
        "eval(",
        "exec(",
    )
    violations = [token for token in forbidden if token in source]
    assert not violations, f"agent_tools.py contains non-read-only calls: {violations}"
