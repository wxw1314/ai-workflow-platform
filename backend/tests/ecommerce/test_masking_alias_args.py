"""Task 10: 工具参数中的 SKU 别名解析测试。

覆盖：
- query_products 返回的 SKU 别名可作为 sku 参数再次查询到同一商品
- 伪造/不存在的别名返回 invalid_argument
- 真实 SKU 参数仍可正常查询
"""

import json
import uuid

import pytest
from sqlmodel import Session

from app.domains.analysis.agent_tools import ToolCallGuard, build_analysis_tools
from app.domains.analysis.masking_policy import SKU_ALIAS_PATTERN
from app.domains.analysis.query_schemas import QueryContext
from app.models import User
from app.models_ecommerce import Platform, Product, ProductStatus, SourceType


@pytest.fixture(autouse=True)
def _cleanup_created_users(db: Session):
    """测试结束后删除本文件创建的临时用户，避免残留数据影响其他用例。"""
    yield
    from sqlmodel import delete, select

    users = db.exec(select(User).where(User.email.like("alias-%@test.local"))).all()
    for user in users:
        db.delete(user)
    db.commit()


def _owner(db: Session) -> User:
    user = User(
        email=f"alias-{uuid.uuid4().hex[:8]}@test.local",
        hashed_password="x",
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _product(db: Session, owner: User, sku: str) -> Product:
    product = Product(
        owner_id=owner.id,
        sku=sku,
        platform=Platform.taobao,
        title=f"商品{sku}",
        status=ProductStatus.active,
        source_type=SourceType.manual,
    )
    db.add(product)
    db.commit()
    db.refresh(product)
    return product


def _tools(db: Session, owner: User) -> dict:
    guard = ToolCallGuard()
    tools = build_analysis_tools(
        session=db,
        context=QueryContext.for_owner(owner.id),
        guard=guard,
    )
    return {tool.name: tool for tool in tools}


def _call(tool, **kwargs) -> dict:
    return json.loads(tool.invoke(kwargs))


def test_query_products_resolves_alias_argument(db: Session) -> None:
    owner = _owner(db)
    product = _product(db, owner, "ALIAS-SKU-1")
    tools = _tools(db, owner)

    listed = _call(tools["query_products"])
    items = listed["data"]["items"]
    assert len(items) == 1
    alias = items[0]["sku"]
    assert alias != "ALIAS-SKU-1"
    assert SKU_ALIAS_PATTERN.fullmatch(alias)

    resolved = _call(tools["query_products"], sku=alias)
    assert resolved["ok"] is True
    assert resolved["data"]["total"] == 1
    assert resolved["data"]["items"][0]["id"] == str(product.id)
    assert resolved["data"]["items"][0]["title"] == product.title


def test_query_products_fake_alias_returns_invalid_argument(db: Session) -> None:
    owner = _owner(db)
    _product(db, owner, "ALIAS-SKU-2")
    tools = _tools(db, owner)

    result = _call(tools["query_products"], sku="s_deadbeef")
    assert result["ok"] is False
    assert result["error"]["code"] == "invalid_argument"


def test_query_products_real_sku_still_works(db: Session) -> None:
    owner = _owner(db)
    product = _product(db, owner, "PLAIN-SKU-3")
    tools = _tools(db, owner)

    result = _call(tools["query_products"], sku="PLAIN-SKU-3")
    assert result["ok"] is True
    assert result["data"]["items"][0]["id"] == str(product.id)


def test_alias_from_other_owner_is_not_resolved(db: Session) -> None:
    owner_a = _owner(db)
    owner_b = _owner(db)
    _product(db, owner_a, "CROSS-SKU-1")
    tools_a = _tools(db, owner_a)
    alias = _call(tools_a["query_products"])["data"]["items"][0]["sku"]

    tools_b = _tools(db, owner_b)
    result = _call(tools_b["query_products"], sku=alias)
    assert result["ok"] is False
    assert result["error"]["code"] == "invalid_argument"
