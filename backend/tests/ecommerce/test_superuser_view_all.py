"""超级用户跨租户只读查看测试。

覆盖：
- superuser（is_superuser=True）可查看其他 owner 的商品、订单、指标、库存、促销、
  销售表现/统计、竞品/快照/分析、定价试算、监控任务/告警/收件人、知识库/文档；
- 普通用户仍严格按 owner 隔离（列表为空、详情 404）；
- 写操作仍仅限本人数据（superuser 也不能改/删他人数据）；
- 分析 Agent 的 QueryContext 在 view_all 时可查询他人数据，脱敏仍正常；
- 默认 QueryContext（view_all=False）保持隔离。
"""

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, delete, select

from app import crud
from app.core.config import settings
from app.domains.analysis.agent_tools import ToolCallGuard, build_analysis_tools
from app.domains.analysis.query_schemas import QueryContext
from app.domains.analysis import query_service
from app.models import Document, KnowledgeBase, User, UserCreate
from app.models_ecommerce import (
    Alert,
    AlertSeverity,
    AlertStatus,
    Competitor,
    CompetitorProduct,
    CompetitorProductLink,
    CompetitorSnapshot,
    CompetitorStatus,
    InventorySnapshot,
    LinkStatus,
    MonitoringTask,
    MonitoringTaskStatus,
    MonitoringTaskType,
    NotificationChannel,
    NotificationRecipient,
    Order,
    OrderItem,
    OrderStatus,
    Platform,
    Product,
    ProductDailyMetric,
    ProductStatus,
    Promotion,
    PromotionDiscountType,
    PromotionProduct,
    PromotionStatus,
    SnapshotStatus,
    SourceType,
)
from tests.utils.user import user_authentication_headers


@pytest.fixture(autouse=True)
def _cleanup_suview_users(db: Session):
    """清理本文件创建的临时用户及其业务数据，避免污染共享测试库。"""
    yield
    users = db.exec(select(User).where(User.email.like("suview-%@example.com"))).all()
    ids = [u.id for u in users]
    if not ids:
        return
    for model in (
        NotificationRecipient,
        Alert,
        MonitoringTask,
        CompetitorSnapshot,
        CompetitorProductLink,
        CompetitorProduct,
        Competitor,
        PromotionProduct,
        Promotion,
        InventorySnapshot,
        ProductDailyMetric,
        OrderItem,
        Order,
        Product,
    ):
        db.exec(delete(model).where(model.owner_id.in_(ids)))
    kbs = db.exec(select(KnowledgeBase).where(KnowledgeBase.owner_id.in_(ids))).all()
    kb_ids = [kb.id for kb in kbs]
    if kb_ids:
        db.exec(delete(Document).where(Document.knowledge_base_id.in_(kb_ids)))
        db.exec(delete(KnowledgeBase).where(KnowledgeBase.id.in_(kb_ids)))
    for user in users:
        db.delete(user)
    db.commit()


def _make_user(db: Session, tag: str, *, is_superuser: bool = False) -> User:
    user = crud.create_user(
        session=db,
        user_create=UserCreate(
            email=f"suview-{tag}-{uuid.uuid4().hex[:8]}@example.com",
            password="password12345",
        ),
    )
    if is_superuser:
        user.is_superuser = True
        db.add(user)
        db.commit()
        db.refresh(user)
    return user


def _headers(client: TestClient, user: User) -> dict[str, str]:
    return user_authentication_headers(
        client=client, email=user.email, password="password12345"
    )


def _seed_owner_data(db: Session, owner: User) -> dict:
    now = datetime.now(UTC)
    product = Product(
        owner_id=owner.id,
        sku="SUVIEW-SKU-1",
        platform=Platform.taobao,
        title="超级用户查看测试商品",
        status=ProductStatus.active,
        list_price=Decimal("100.00"),
        currency="CNY",
        source_type=SourceType.manual,
    )
    db.add(product)
    db.commit()
    db.refresh(product)

    order = Order(
        owner_id=owner.id,
        order_no="SUVIEW-ORDER-1",
        platform=Platform.taobao,
        status=OrderStatus.paid,
        ordered_at=now,
        paid_at=now,
        currency="CNY",
        total_amount=Decimal("200.00"),
        source_type=SourceType.manual,
    )
    db.add(order)
    db.commit()
    db.refresh(order)
    item = OrderItem(
        owner_id=owner.id,
        order_id=order.id,
        product_id=product.id,
        quantity=2,
        unit_price=Decimal("100.00"),
        line_amount=Decimal("200.00"),
        currency="CNY",
        source_type=SourceType.manual,
    )
    db.add(item)

    metric = ProductDailyMetric(
        owner_id=owner.id,
        product_id=product.id,
        metric_date=date.today(),
        visits=100,
        orders=2,
        units_sold=2,
        revenue=Decimal("200.00"),
        refund_amount=Decimal("0.00"),
        currency="CNY",
        source_type=SourceType.manual,
    )
    db.add(metric)

    snapshot = InventorySnapshot(
        owner_id=owner.id,
        product_id=product.id,
        quantity_on_hand=20,
        observed_at=now,
        warehouse="A",
        source_type=SourceType.manual,
    )
    db.add(snapshot)

    promotion = Promotion(
        owner_id=owner.id,
        name="超级用户促销",
        status=PromotionStatus.active,
        discount_type=PromotionDiscountType.percent_off,
        discount_value=Decimal("90"),
        starts_at=now - timedelta(days=1),
        ends_at=now + timedelta(days=7),
        source_type=SourceType.manual,
    )
    db.add(promotion)
    db.commit()
    db.refresh(promotion)
    db.add(
        PromotionProduct(
            owner_id=owner.id,
            promotion_id=promotion.id,
            product_id=product.id,
        )
    )

    competitor = Competitor(
        owner_id=owner.id,
        name="超级用户竞品",
        platform=Platform.taobao,
        status=CompetitorStatus.active,
        source_type=SourceType.manual,
    )
    db.add(competitor)
    db.commit()
    db.refresh(competitor)
    competitor_product = CompetitorProduct(
        owner_id=owner.id,
        competitor_id=competitor.id,
        external_id="SUVIEW-EXT-1",
        display_name="竞品商品",
        status=CompetitorStatus.active,
        source_type=SourceType.manual,
    )
    db.add(competitor_product)
    db.commit()
    db.refresh(competitor_product)
    db.add(
        CompetitorSnapshot(
            owner_id=owner.id,
            competitor_product_id=competitor_product.id,
            price=Decimal("80.00"),
            currency="CNY",
            status=SnapshotStatus.ok,
            observed_at=now - timedelta(days=1),
            collected_at=now,
            source_type=SourceType.manual,
        )
    )
    db.add(
        CompetitorSnapshot(
            owner_id=owner.id,
            competitor_product_id=competitor_product.id,
            price=Decimal("85.00"),
            currency="CNY",
            status=SnapshotStatus.ok,
            observed_at=now,
            collected_at=now,
            source_type=SourceType.manual,
        )
    )
    db.add(
        CompetitorProductLink(
            owner_id=owner.id,
            competitor_product_id=competitor_product.id,
            product_id=product.id,
            status=LinkStatus.active,
        )
    )

    task = MonitoringTask(
        owner_id=owner.id,
        task_type=MonitoringTaskType.metric_monitor,
        target_id=product.id,
        name="超级用户监控任务",
        status=MonitoringTaskStatus.active,
        frequency_minutes=60,
    )
    db.add(task)
    db.commit()
    db.refresh(task)

    alert = Alert(
        owner_id=owner.id,
        task_id=task.id,
        rule_key="suview-rule",
        severity=AlertSeverity.warning,
        status=AlertStatus.open,
    )
    db.add(alert)

    recipient = NotificationRecipient(
        owner_id=owner.id,
        channel=NotificationChannel.in_app,
        address="suview-recipient@example.com",
    )
    db.add(recipient)

    kb = KnowledgeBase(
        owner_id=owner.id,
        name="超级用户知识库",
        category="other",
    )
    db.add(kb)
    db.commit()
    db.refresh(kb)
    document = Document(
        filename="suview.txt",
        content_type="text/plain",
        size=10,
        storage_path="suview/suview.txt",
        knowledge_base_id=kb.id,
    )
    db.add(document)
    db.commit()
    db.refresh(document)
    db.refresh(alert)
    db.refresh(recipient)
    return {
        "product": product,
        "order": order,
        "promotion": promotion,
        "competitor": competitor,
        "competitor_product": competitor_product,
        "task": task,
        "alert": alert,
        "recipient": recipient,
        "kb": kb,
        "document": document,
    }


def test_superuser_can_list_and_get_other_owner_products(
    client: TestClient, db: Session
) -> None:
    owner = _make_user(db, "owner")
    admin = _make_user(db, "admin", is_superuser=True)
    other = _make_user(db, "other")
    data = _seed_owner_data(db, owner)
    product_id = data["product"].id

    r = client.get(f"{settings.API_V1_STR}/products/{product_id}", headers=_headers(client, admin))
    assert r.status_code == 200, r.text
    assert r.json()["sku"] == "SUVIEW-SKU-1"

    r = client.get(
        f"{settings.API_V1_STR}/products/",
        params={"title": "超级用户查看测试商品"},
        headers=_headers(client, admin),
    )
    assert r.status_code == 200
    assert any(item["id"] == str(product_id) for item in r.json()["data"])

    # 普通用户仍隔离
    r = client.get(f"{settings.API_V1_STR}/products/{product_id}", headers=_headers(client, other))
    assert r.status_code == 404
    r = client.get(
        f"{settings.API_V1_STR}/products/",
        params={"title": "超级用户查看测试商品"},
        headers=_headers(client, other),
    )
    assert r.status_code == 200
    assert r.json()["count"] == 0


def test_superuser_writes_remain_owner_scoped(client: TestClient, db: Session) -> None:
    owner = _make_user(db, "owner-write")
    admin = _make_user(db, "admin-write", is_superuser=True)
    data = _seed_owner_data(db, owner)
    product_id = data["product"].id

    r = client.patch(
        f"{settings.API_V1_STR}/products/{product_id}",
        json={"title": "不应被超级用户修改"},
        headers=_headers(client, admin),
    )
    assert r.status_code == 404


def test_superuser_can_view_other_owner_orders(client: TestClient, db: Session) -> None:
    owner = _make_user(db, "owner-order")
    admin = _make_user(db, "admin-order", is_superuser=True)
    other = _make_user(db, "other-order")
    data = _seed_owner_data(db, owner)
    order_id = data["order"].id

    r = client.get(f"{settings.API_V1_STR}/orders/{order_id}", headers=_headers(client, admin))
    assert r.status_code == 200, r.text
    assert r.json()["order_no"] == "SUVIEW-ORDER-1"
    r = client.get(f"{settings.API_V1_STR}/orders/", headers=_headers(client, admin))
    assert r.status_code == 200
    assert any(o["id"] == str(order_id) for o in r.json()["data"])

    r = client.get(f"{settings.API_V1_STR}/orders/{order_id}", headers=_headers(client, other))
    assert r.status_code == 404


def test_superuser_can_view_sales_metrics_and_promotions(
    client: TestClient, db: Session
) -> None:
    owner = _make_user(db, "owner-sales")
    admin = _make_user(db, "admin-sales", is_superuser=True)
    data = _seed_owner_data(db, owner)
    pid = data["product"].id
    today = date.today().isoformat()
    h = _headers(client, admin)

    r = client.get(
        f"{settings.API_V1_STR}/products/{pid}/daily-metrics",
        params={"date_from": today, "date_to": today},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert r.json()["count"] == 1

    r = client.get(f"{settings.API_V1_STR}/products/{pid}/inventory", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["quantity_on_hand"] == 20

    r = client.get(f"{settings.API_V1_STR}/promotions", headers=h)
    assert r.status_code == 200, r.text
    assert any(p["id"] == str(data["promotion"].id) for p in r.json()["data"])

    r = client.get(
        f"{settings.API_V1_STR}/sales/performance/products/{pid}/trend",
        params={"date_from": today, "date_to": today},
        headers=h,
    )
    assert r.status_code == 200, r.text

    r = client.get(
        f"{settings.API_V1_STR}/sales/stats/products/{pid}/aggregate",
        params={"date_from": today, "date_to": today},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert r.json()["order_count"] == 1


def test_superuser_can_view_competitors_and_analysis(
    client: TestClient, db: Session
) -> None:
    owner = _make_user(db, "owner-comp")
    admin = _make_user(db, "admin-comp", is_superuser=True)
    data = _seed_owner_data(db, owner)
    h = _headers(client, admin)
    cid = data["competitor"].id
    cpid = data["competitor_product"].id
    pid = data["product"].id

    assert client.get(f"{settings.API_V1_STR}/competitors/{cid}", headers=h).status_code == 200
    assert client.get(f"{settings.API_V1_STR}/competitor-products/{cpid}", headers=h).status_code == 200
    assert client.get(f"{settings.API_V1_STR}/competitor-products/{cpid}/links", headers=h).status_code == 200
    assert client.get(f"{settings.API_V1_STR}/competitor-products/{cpid}/price-change", headers=h).status_code == 200
    assert client.get(f"{settings.API_V1_STR}/products/{pid}/price-gap", headers=h).status_code == 200

    now = datetime.now(UTC)
    r = client.get(
        f"{settings.API_V1_STR}/competitor-products/{cpid}/snapshots",
        params={"start": (now - timedelta(days=2)).isoformat(), "end": (now + timedelta(days=1)).isoformat()},
        headers=h,
    )
    assert r.status_code == 200, r.text
    assert r.json()["count"] == 2


def test_superuser_can_preview_other_owner_pricing(client: TestClient, db: Session) -> None:
    owner = _make_user(db, "owner-price")
    admin = _make_user(db, "admin-price", is_superuser=True)
    data = _seed_owner_data(db, owner)
    pid = data["product"].id

    r = client.post(
        f"{settings.API_V1_STR}/pricing/products/{pid}/preview",
        json={"candidate_prices": ["120.00"]},
        headers=_headers(client, admin),
    )
    assert r.status_code == 200, r.text


def test_superuser_can_view_monitoring_and_alerts(client: TestClient, db: Session) -> None:
    owner = _make_user(db, "owner-mon")
    admin = _make_user(db, "admin-mon", is_superuser=True)
    data = _seed_owner_data(db, owner)
    h = _headers(client, admin)

    r = client.get(f"{settings.API_V1_STR}/monitoring-tasks", headers=h)
    assert r.status_code == 200
    assert any(t["id"] == str(data["task"].id) for t in r.json()["data"])
    assert client.get(f"{settings.API_V1_STR}/monitoring-tasks/{data['task'].id}", headers=h).status_code == 200
    assert client.get(f"{settings.API_V1_STR}/monitoring-tasks/{data['task'].id}/runs", headers=h).status_code == 200

    r = client.get(f"{settings.API_V1_STR}/alerts", headers=h)
    assert r.status_code == 200
    assert any(a["id"] == str(data["alert"].id) for a in r.json()["data"])
    assert client.get(f"{settings.API_V1_STR}/alerts/{data['alert'].id}", headers=h).status_code == 200

    r = client.get(f"{settings.API_V1_STR}/notification-recipients", headers=h)
    assert r.status_code == 200
    assert any(x["id"] == str(data["recipient"].id) for x in r.json())


def test_superuser_can_view_knowledge_bases_and_documents(
    client: TestClient, db: Session
) -> None:
    owner = _make_user(db, "owner-kb")
    admin = _make_user(db, "admin-kb", is_superuser=True)
    data = _seed_owner_data(db, owner)
    h = _headers(client, admin)
    kb_id = data["kb"].id

    r = client.get(f"{settings.API_V1_STR}/knowledge-bases/", headers=h)
    assert r.status_code == 200
    assert any(k["id"] == str(kb_id) for k in r.json()["data"])
    assert client.get(f"{settings.API_V1_STR}/knowledge-bases/{kb_id}", headers=h).status_code == 200
    r = client.get(f"{settings.API_V1_STR}/knowledge-bases/{kb_id}/documents", headers=h)
    assert r.status_code == 200
    assert r.json()["count"] == 1


def test_superuser_query_context_view_all_and_agent_tools(db: Session) -> None:
    owner = _make_user(db, "owner-query")
    admin = _make_user(db, "admin-query", is_superuser=True)
    data = _seed_owner_data(db, owner)
    pid = data["product"].id

    # 默认上下文仍隔离
    isolated = query_service.list_products(db, QueryContext.for_owner(admin.id))
    assert all(item.id != pid for item in isolated.items)

    # view_all 可查到他人数据
    ctx = QueryContext.for_owner(admin.id, view_all=True)
    result = query_service.list_products(db, ctx, title="超级用户查看测试商品")
    assert result.total == 1
    assert result.items[0].id == pid
    detail = query_service.get_product_detail(db, ctx, product_id=pid)
    assert detail.value.id == pid

    guard = ToolCallGuard()
    tools = {
        tool.name: tool
        for tool in build_analysis_tools(session=db, context=ctx, guard=guard)
    }
    payload = json.loads(tools["query_products"].invoke({"product_id": str(pid)}))
    assert payload["data"]["total"] == 1
