"""自有商品按名称/ID/SKU 精确查到的测试。

覆盖：
- list_products(title=...) 子串匹配、大小写不敏感、租户隔离、空参数拒绝
- 名称里的 % / _ 按字面量处理，不做通配符
- query_products 工具支持 title 参数，并可与 platform 组合
- 精确 ID / SKU / 别名依然能查到同一商品
"""

import json
import uuid
from decimal import Decimal

import pytest
from sqlmodel import Session

from app.domains.analysis.agent_tools import ToolCallGuard, build_analysis_tools
from app.domains.analysis.query_schemas import QueryContext, QueryError, QueryErrorCode
from app.models import User
from app.models_ecommerce import Platform, Product, ProductStatus, SourceType


@pytest.fixture(autouse=True)
def _cleanup_created_users(db: Session):
    """测试结束后删除本文件创建的临时用户，避免残留数据影响其他用例。"""
    yield
    from sqlmodel import select

    users = db.exec(select(User).where(User.email.like("title-%@test.local"))).all()
    for user in users:
        db.delete(user)
    db.commit()


def _owner(db: Session) -> User:
    user = User(
        email=f"title-{uuid.uuid4().hex[:8]}@test.local",
        hashed_password="x",
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _product(db: Session, owner: User, sku: str, title: str, platform=Platform.taobao) -> Product:
    product = Product(
        owner_id=owner.id,
        sku=sku,
        platform=platform,
        title=title,
        status=ProductStatus.active,
        list_price=Decimal("99.00"),
        source_type=SourceType.manual,
    )
    db.add(product)
    db.commit()
    db.refresh(product)
    return product


def _tools(db: Session, owner: User) -> dict:
    guard = ToolCallGuard()
    return {
        tool.name: tool
        for tool in build_analysis_tools(
            session=db, context=QueryContext.for_owner(owner.id), guard=guard
        )
    }


def _call(tool, **kwargs) -> dict:
    return json.loads(tool.invoke(kwargs))


def test_title_partial_match(db: Session) -> None:
    from app.domains.analysis.query_service import list_products

    owner = _owner(db)
    make = _product(db, owner, "T-1", "自有商品 保温杯")
    _product(db, owner, "T-2", "其他配件")

    result = list_products(db, QueryContext.for_owner(owner.id), title="保温杯")
    assert result.total == 1
    assert result.items[0].id == make.id


def test_title_case_insensitive(db: Session) -> None:
    from app.domains.analysis.query_service import list_products

    owner = _owner(db)
    _product(db, owner, "T-1", "USB Cable Type-C")

    result = list_products(db, QueryContext.for_owner(owner.id), title="usb")
    assert result.total == 1


def test_title_isolates_tenants(db: Session) -> None:
    from app.domains.analysis.query_service import list_products

    owner_a = _owner(db)
    owner_b = _owner(db)
    _product(db, owner_a, "T-1", "保温杯 A")
    _product(db, owner_b, "T-2", "保温杯 B")

    result = list_products(db, QueryContext.for_owner(owner_b.id), title="保温杯")
    assert result.total == 1
    assert result.items[0].sku == "T-2"


def test_title_literal_wildcards(db: Session) -> None:
    from app.domains.analysis.query_service import list_products

    owner = _owner(db)
    hit = _product(db, owner, "T-1", "100%纯棉 T恤")
    _product(db, owner, "T-2", "100X纯棉 长裤")

    result = list_products(db, QueryContext.for_owner(owner.id), title="100%")
    assert result.total == 1
    assert result.items[0].id == hit.id


@pytest.mark.parametrize("title", [" ", "", "x" * 201])
def test_title_invalid_argument(db: Session, title: str) -> None:
    from app.domains.analysis.query_service import list_products

    owner = _owner(db)
    with pytest.raises(QueryError) as exc:
        list_products(db, QueryContext.for_owner(owner.id), title=title)
    assert exc.value.code is QueryErrorCode.invalid_argument


def test_query_products_tool_accepts_title(db: Session) -> None:
    owner = _owner(db)
    target = _product(db, owner, "SKU-A", "目标保温杯")
    _product(db, owner, "SKU-B", "其他商品")
    tools = _tools(db, owner)

    schema = tools["query_products"].args_schema.model_json_schema()
    assert "title" in schema["properties"]

    result = _call(tools["query_products"], title="保温杯")
    assert result["ok"] is True
    assert result["data"]["total"] == 1
    assert result["data"]["items"][0]["id"] == str(target.id)
    assert result["data"]["items"][0]["title"] == "目标保温杯"


def test_query_products_title_combines_with_platform(db: Session) -> None:
    owner = _owner(db)
    _product(db, owner, "SKU-TB", "同款保温杯", platform=Platform.taobao)
    _product(db, owner, "SKU-JD", "同款保温杯", platform=Platform.jd)
    tools = _tools(db, owner)

    result = _call(tools["query_products"], title="同款保温杯", platform="taobao")
    assert result["data"]["total"] == 1
    assert result["data"]["items"][0]["title"] == "同款保温杯"


def test_exact_id_sku_and_alias_still_resolve(db: Session) -> None:
    owner = _owner(db)
    target = _product(db, owner, "REAL-SKU-9", "目标商品")
    tools = _tools(db, owner)

    by_id = _call(tools["query_products"], product_id=str(target.id))
    assert by_id["data"]["items"][0]["id"] == str(target.id)

    by_sku = _call(tools["query_products"], sku="REAL-SKU-9")
    assert by_sku["data"]["items"][0]["id"] == str(target.id)

    alias = by_id["data"]["items"][0]["sku"]
    by_alias = _call(tools["query_products"], sku=alias)
    assert by_alias["data"]["items"][0]["id"] == str(target.id)


def test_title_no_match_is_explicit(db: Session) -> None:
    owner = _owner(db)
    _product(db, owner, "SKU-A", "目标保温杯")
    tools = _tools(db, owner)

    result = _call(tools["query_products"], title="不存在的东西")
    assert result["ok"] is True
    assert result["data"]["total"] == 0
    assert result["notes"]


def test_products_api_supports_title_and_sku_filters(client, db: Session, normal_user_token_headers: dict) -> None:
    from app.core.config import settings
    from app.models import User as UserModel
    from sqlmodel import select

    header_user = db.exec(
        select(UserModel).where(UserModel.email == settings.EMAIL_TEST_USER)
    ).first()
    assert header_user is not None
    mine = _product(db, header_user, f"API-TITLE-{uuid.uuid4().hex[:6]}", "接口名称查询商品")
    try:
        r = client.get(
            f"{settings.API_V1_STR}/products/",
            params={"title": "名称查询"},
            headers=normal_user_token_headers,
        )
        assert r.status_code == 200, r.text
        assert [item["id"] for item in r.json()["data"]] == [str(mine.id)]
        r2 = client.get(
            f"{settings.API_V1_STR}/products/",
            params={"sku": mine.sku},
            headers=normal_user_token_headers,
        )
        assert r2.status_code == 200, r2.text
        assert [item["id"] for item in r2.json()["data"]] == [str(mine.id)]
    finally:
        db.delete(mine)
        db.commit()
