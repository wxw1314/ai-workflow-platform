"""真实商品查询链路：精确筛选、账号隔离，以及发现商品后的计划流转。"""

import asyncio
import json
from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy import CheckConstraint, MetaData, event
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine

from app.domains.analysis import query_service
from app.domains.analysis.agent_tools import ToolCallGuard, build_analysis_tools
from app.domains.analysis.analysis_agent_service import (
    AnalysisAgentService,
    UsageTracker,
)
from app.domains.analysis.plan_schemas import AnalysisPlan, PlanStep
from app.domains.analysis.product_lookup import normalize_product_lookup
from app.domains.analysis.query_schemas import QueryContext, QueryError
from app.domains.products.service import get_products
from app.domains.sales.performance_schemas import ProductTrend
from app.domains.sales.stats_schemas import AggregateSales
from app.models import User
from app.models_ecommerce import Platform, Product

TARGET = UUID("c62f7af8-5553-44c0-841b-c22d2bcbf5a4")
NOW = datetime(2026, 12, 17, 4, tzinfo=UTC)


@pytest.mark.parametrize("sku_prefix", ["SKU：", "sku 是 ", 'SKU="'])
def test_uuid_shaped_sku_is_not_reinterpreted_as_product_id(sku_prefix):
    plan = AnalysisPlan(
        steps=[PlanStep(tool="query_products", args={"sku": str(TARGET), "skip": 80})]
    )
    normalized = normalize_product_lookup(
        plan, f"查一下 {sku_prefix}{TARGET} 是什么商品"
    )
    assert normalized.steps[0].args == {"sku": str(TARGET), "skip": 0}


@pytest.fixture
def product_store():
    # 真实 ToolNode 在工作线程调用同步工具；测试连接共享内存库，避免访问业务数据库。
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _record):
        connection.execute("PRAGMA foreign_keys=ON")

    metadata = MetaData()
    from app.domains.analysis.masking_models import AnalysisSkuAlias

    for model in (User, Product, AnalysisSkuAlias):
        table = model.__table__.to_metadata(metadata)
        for constraint in list(table.constraints):
            if isinstance(constraint, CheckConstraint) and " ~ " in str(
                constraint.sqltext
            ):
                table.constraints.remove(constraint)
                table.append_constraint(CheckConstraint("length(currency)=3"))
    metadata.create_all(engine)
    owner, other = uuid4(), uuid4()
    with Session(engine) as session:
        session.add_all(
            [
                User(id=owner, email="lookup@example.com", hashed_password="unused"),
                User(
                    id=other, email="other-lookup@example.com", hashed_password="unused"
                ),
            ]
        )
        session.flush()
        products = [
            Product(
                id=TARGET,
                owner_id=owner,
                sku="EXACT",
                platform=Platform.taobao,
                title="目标保温杯",
                category="家居",
                list_price=Decimal("99"),
            ),
            Product(
                owner_id=owner,
                sku="EXACT",
                platform=Platform.jd,
                title="京东同SKU商品",
                category="家居",
                list_price=Decimal("88"),
            ),
            Product(
                owner_id=owner,
                sku="EXACT-X",
                platform=Platform.taobao,
                title="不同SKU商品",
            ),
            Product(
                owner_id=other,
                sku="EXACT",
                platform=Platform.taobao,
                title="其他账号商品",
            ),
        ]
        session.add_all(products)
        # 超过旧计划遍历的100条，证明精确定位与全量列表中的位置无关。
        session.add_all(
            [
                Product(
                    id=UUID(int=i + 1),
                    owner_id=owner,
                    sku=f"FILL-{i}",
                    platform=Platform.taobao,
                    title=f"其他商品{i}",
                )
                for i in range(130)
            ]
        )
        session.commit()
        guard = ToolCallGuard()
        tools = {
            t.name: t
            for t in build_analysis_tools(
                session=session,
                context=QueryContext.for_owner(owner),
                guard=guard,
            )
        }
        yield session, owner, products, tools
    engine.dispose()


def test_exact_id_does_not_depend_on_the_full_list_position(product_store):
    session, owner, products, tools = product_store
    assert {"product_id", "sku"} <= tools[
        "query_products"
    ].args_schema.model_fields.keys()
    result = json.loads(tools["query_products"].invoke({"product_id": str(TARGET)}))
    assert result["ok"] and not result["is_empty"]
    assert result["data"]["total"] == 1
    assert result["data"]["items"][0]["title"] == "目标保温杯"
    assert result["data"]["items"][0]["id"] == str(TARGET)
    assert result["data"]["truncated"] is False
    # 原有列表行为与其他账号隔离均保留。
    records, total = get_products(session=session, owner_id=owner)
    assert total == 133 and len(records) == 20
    for pid in (products[3].id, uuid4()):
        hidden = json.loads(tools["query_products"].invoke({"product_id": str(pid)}))
        assert hidden["ok"] and hidden["is_empty"]
        assert hidden["data"]["total"] == 0 and hidden["data"]["items"] == []


def test_exact_sku_preserves_platform_candidates_and_combines_filters(product_store):
    session, owner, _products, tools = product_store
    result = json.loads(tools["query_products"].invoke({"sku": "EXACT", "limit": 1}))
    assert result["data"]["total"] == 2 and result["data"]["truncated"]
    assert any("确认平台" in note for note in result["notes"])
    specific = json.loads(
        tools["query_products"].invoke(
            {"sku": "EXACT", "platform": "taobao", "category": "家居", "max_price": 100}
        )
    )
    assert specific["data"]["total"] == 1
    assert specific["data"]["items"][0]["id"] == str(TARGET)
    for args in (
        {"product_id": str(TARGET), "sku": "EXACT-X"},
        {"product_id": str(TARGET), "platform": "jd"},
        {"product_id": str(TARGET), "category": "其他"},
        {"sku": "EXACT", "max_price": 80},
        {"sku": "EXAC"},
    ):
        empty = json.loads(tools["query_products"].invoke(args))
        assert empty["ok"] and empty["is_empty"] and empty["data"]["total"] == 0
    with pytest.raises(QueryError):
        query_service.list_products(session, QueryContext.for_owner(owner), sku=" ")


@pytest.mark.parametrize("product_id", ["bad-id", ""])
def test_bad_id_is_not_a_global_lookup(product_store, product_id):
    tools = product_store[3]
    result = json.loads(tools["query_products"].invoke({"product_id": product_id}))
    assert result["ok"] is False and result["error"]["code"] == "invalid_argument"


@pytest.mark.parametrize(
    "scenario",
    ["id_info", "sku_info", "sku_ambiguous", "sku_sales", "id_sales", "missing"],
)
def test_exact_lookup_graph_stops_or_continues_to_real_sales_tool(
    product_store, monkeypatch, scenario
):
    session, owner, products, tools = product_store
    sales = scenario in {"sku_sales", "id_sales"}
    if scenario == "id_info":
        query = f"帮我查下商品 {TARGET} 是什么东西"
        # 即使模型仍猜两个分页窗口，也应补回原始 ID、归零偏移并去重。
        steps = [PlanStep(tool="query_products", args={"skip": n}) for n in (80, 100)]
    elif scenario == "id_sales":
        query = f"最近7天商品 {TARGET} 的销量怎么样"
        steps = [PlanStep(tool="query_products", args={"skip": 80})]
    elif scenario == "missing":
        query = f"商品 {uuid4()} 是什么东西"
        steps = [PlanStep(tool="query_products")]
    else:
        sku = "EXACT-X" if scenario == "sku_info" else "EXACT"
        query = (
            f"SKU {sku} 是什么商品"
            if scenario == "sku_info"
            else f"最近7天SKU {sku} 的销量怎么样"
        )
        args = {"sku": sku, "skip": 80, "limit": 1}
        if scenario == "sku_sales":
            query += "，淘宝平台"
            args["platform"] = "taobao"
        steps = [PlanStep(tool="query_products", args=args)]

    start, end = date(2026, 12, 11), date(2026, 12, 17)
    aggregate = MagicMock(
        return_value=AggregateSales(
            product_id=TARGET,
            date_from=start,
            date_to=end,
            days_in_range=7,
            days_with_orders=1,
            currency="CNY",
            total_revenue=Decimal("99"),
            total_units_sold=1,
            order_count=1,
        )
    )
    trend = MagicMock(
        return_value=ProductTrend(
            product_id=TARGET,
            date_from=start,
            date_to=end,
            days_in_range=7,
            days_with_orders=0,
            currency="CNY",
            points=[],
        )
    )
    monkeypatch.setattr(query_service, "aggregate_sales", aggregate)
    monkeypatch.setattr(query_service, "performance_product_trend", trend)
    service = AnalysisAgentService.__new__(AnalysisAgentService)
    service._build_all_tools = MagicMock(return_value=list(tools.values()))
    followup = AnalysisPlan(
        steps=[
            PlanStep(
                tool="query_product_sales",
                args={"product_id": str(TARGET), "include_trend": True},
            )
        ]
    )
    service._plan_once = AsyncMock(side_effect=[AnalysisPlan(steps=steps), followup])
    service.chat_model = MagicMock()
    service.chat_model.ainvoke = AsyncMock(
        return_value=AIMessage(content="根据返回结果回答；SKU多候选时请确认平台。")
    )

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz or UTC)

    with patch("app.domains.analysis.analysis_agent_service.datetime", Clock):
        graph = service._build_plan_graph(
            session=session,
            owner_id=owner,
            guard=ToolCallGuard(),
            checkpointer=MemorySaver(),
            thread_id="exact-lookup",
            usage=UsageTracker(),
        )
    result = asyncio.run(
        graph.ainvoke(
            {"messages": [HumanMessage(content=query)]},
            config={"configurable": {"thread_id": "exact-lookup"}},
        )
    )
    assert service._plan_once.await_count == (2 if sales else 1)
    assert len(result["plan_history"][0]["steps"]) == 1
    assert result["plan_history"][0]["steps"][0]["args"].get("skip", 0) == 0
    if sales:
        aggregate.assert_called_once_with(
            session=session,
            owner_id=owner,
            product_id=TARGET,
            date_from=start,
            date_to=end,
        )
        trend.assert_called_once()
        replan_context = service._plan_once.await_args_list[1].args[0][1].content
        assert str(TARGET) in replan_context and "目标保温杯" in replan_context
    else:
        aggregate.assert_not_called()
        if scenario == "sku_ambiguous":
            prompt = service.chat_model.ainvoke.await_args.args[0]
            assert any("确认平台" in message.content for message in prompt)


def test_title_lookup_is_terminal_and_resets_skip(product_store):
    """用户只给商品名称时，query_products(title=...) 一次定位即可成文，且不从猜测页码开始。"""
    from app.domains.analysis.product_lookup import product_lookup_is_terminal

    plan = AnalysisPlan(
        steps=[
            PlanStep(
                tool="query_products",
                args={"title": "目标保温杯", "skip": 80},
                purpose="定位商品",
            )
        ]
    )
    normalized = normalize_product_lookup(plan, "目标保温杯是什么商品")
    assert normalized.steps[0].args["skip"] == 0
    assert normalized.steps[0].args["title"] == "目标保温杯"
    from langchain_core.messages import ToolMessage

    message = ToolMessage(
        name="query_products",
        tool_call_id="t1",
        content=json.dumps(
            {"ok": True, "data": {"total": 1, "items": [{"title": "目标保温杯"}]}}
        ),
    )
    assert product_lookup_is_terminal(normalized, "目标保温杯是什么商品", [message])
    ambiguous = ToolMessage(
        name="query_products",
        tool_call_id="t2",
        content=json.dumps({"ok": True, "data": {"total": 2, "items": []}}),
    )
    assert product_lookup_is_terminal(
        normalized, "目标保温杯最近7天的销量怎么样", [ambiguous]
    )
