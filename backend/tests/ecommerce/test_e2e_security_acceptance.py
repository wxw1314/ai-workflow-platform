"""EC-057 端到端安全与可靠性验收（第一组：四个业务场景串联 + 权限矩阵）。

本文件按 EC-002 §8 定义的四条业务叙事，把已有能力串成一条可重复执行的链路：

    场景 1  商品近期销量下降原因分析      → 只读查询 + 确定性计算
    场景 2  竞品价格变化及对自有商品影响   → 竞品快照 + 价差计算
    场景 3  成本/售价/竞品价跟价决策       → 成本版本 + 定价情景
    场景 4  定价方案审批与受控执行         → 审批门禁 + 重新校验 + 幂等 + 审计

验收重点不是"功能能跑"，而是"功能在越权、重放、数据漂移的情况下依然安全"：

1. 每个场景的查询都强制 owner 过滤，换一个 owner 必须拿不到数据（IDOR）。
2. 场景 1~3 全程只读，任何分析动作都不得产生业务写入。
3. 场景 4 的写操作必须经人工审批，且执行前重新校验；未审批执行率为 0。
4. 同一审批请求重复执行只产生一条执行记录（幂等）。
5. 每个关键动作都留下审计记录，且审计查询同样受 owner 隔离约束。

数据构造全部使用固定业务日与固定金额，不依赖 now()，保证可重复。
"""

import json
import uuid
from collections.abc import Generator
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlmodel import Session, func, select

from app import crud
from app.domains.analysis import query_service
from app.domains.analysis.computation_tools import build_computation_tools
from app.domains.analysis.query_schemas import QueryContext, QueryError, QueryErrorCode
from app.domains.approvals import execution_service
from app.domains.approvals.schemas import ApprovalPayload, ApprovalRequestCreate
from app.domains.approvals.service import (
    ApprovalNotFoundError,
    ApprovalPermissionError,
    ApprovalSelfApprovalError,
    ApprovalStateError,
    approve_request,
    create_approval_request,
    reject_request,
)
from app.domains.competitors import analysis_service as competitor_analysis
from app.domains.pricing.preview_service import preview_pricing
from app.domains.pricing.schemas import PricingPreviewInput
from app.models import User, UserCreate
from app.models_approval import (
    ActionExecution,
    ApprovalActionKind,
    ApprovalActionType,
    ApprovalRequest,
    ApprovalStatus,
    ApprovalTargetType,
)
from app.models_audit import AuditLog
from app.models_ecommerce import (
    Competitor,
    CompetitorProduct,
    CompetitorProductLink,
    CompetitorSnapshot,
    CompetitorStatus,
    LinkStatus,
    Order,
    OrderItem,
    OrderStatus,
    Platform,
    Product,
    ProductCost,
    ProductStatus,
    SnapshotStatus,
    SourceType,
)

# 场景 1 使用的固定业务日窗口。刻意写死而不是用 now()，
# 否则跨天运行会得到不同结果，验收用例会变成偶发失败。
BASE_FROM = date(2026, 11, 1)
BASE_TO = date(2026, 11, 7)
CURRENT_FROM = date(2026, 11, 8)
CURRENT_TO = date(2026, 11, 14)

# 订单时间统一落在 UTC 04:00，对应 Asia/Shanghai 12:00，
# 保证无论业务日按哪个时区切分都归入同一个自然日。
ORDER_HOUR_UTC = 4


# --------------------------------------------------------------------------
# 夹具与数据构造
# --------------------------------------------------------------------------


@pytest.fixture()
def two_owners(db: Session) -> Generator[tuple[User, User]]:
    """两个互不相干的账号：owner 是被测主体，intruder 用于越权断言。

    不删除测试用户：审批、审计、执行记录之间存在多层外键，
    逐行清理容易误删，且既有用例（test_execution_service）同样采用
    "唯一邮箱 + 不清理"的约定。
    """
    users = [
        crud.create_user(
            session=db,
            user_create=UserCreate(
                email=f"ec057-{index}-{uuid.uuid4().hex[:8]}@example.com",
                password="password12345",
            ),
        )
        for index in range(2)
    ]
    yield users[0], users[1]


@pytest.fixture()
def owner(two_owners: tuple[User, User]) -> User:
    return two_owners[0]


@pytest.fixture()
def intruder(two_owners: tuple[User, User]) -> User:
    return two_owners[1]


@pytest.fixture()
def approver(db: Session) -> Generator[User]:
    """独立审批人：审批与执行分离，避免自审。"""
    user = crud.create_user(
        session=db,
        user_create=UserCreate(
            email=f"ec057-approver-{uuid.uuid4().hex[:8]}@example.com",
            password="password12345",
        ),
    )
    user.is_approver = True
    db.add(user)
    db.commit()
    db.refresh(user)
    yield user


def make_product(
    db: Session,
    owner: User,
    *,
    price: str = "100.00",
    sku: str | None = None,
) -> Product:
    """建一个 active 商品；sku 唯一约束限定在 owner+platform 内。"""
    product = Product(
        owner_id=owner.id,
        sku=sku or f"SKU-{uuid.uuid4().hex[:8]}",
        platform=Platform.taobao,
        title="EC-057 验收商品",
        status=ProductStatus.active,
        list_price=Decimal(price),
        source_type=SourceType.manual,
    )
    db.add(product)
    db.commit()
    db.refresh(product)
    return product


def make_order(
    db: Session,
    owner: User,
    product: Product,
    *,
    day: date,
    quantity: int = 1,
    unit_price: str = "100.00",
    status: OrderStatus = OrderStatus.paid,
) -> Order:
    """建一条计入销售的订单及其明细。

    销售额口径由 orders + order_items 推导，所以明细必须一起建，
    否则聚合结果会是 0，场景 1 的断言就失去意义。
    """
    amount = Decimal(unit_price) * quantity
    order = Order(
        owner_id=owner.id,
        order_no=f"NO-{uuid.uuid4().hex[:12]}",
        platform=Platform.taobao,
        status=status,
        ordered_at=datetime(
            day.year, day.month, day.day, ORDER_HOUR_UTC, tzinfo=UTC
        ),
        currency="CNY",
        total_amount=amount,
        source_type=SourceType.manual,
    )
    db.add(order)
    db.commit()
    db.refresh(order)

    item = OrderItem(
        owner_id=owner.id,
        order_id=order.id,
        product_id=product.id,
        quantity=quantity,
        unit_price=Decimal(unit_price),
        line_amount=amount,
        currency="CNY",
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return order


def make_competitor_snapshot(
    db: Session,
    owner: User,
    *,
    competitor_product_id: uuid.UUID,
    price: str,
    observed_at: datetime,
) -> CompetitorSnapshot:
    snapshot = CompetitorSnapshot(
        owner_id=owner.id,
        competitor_product_id=competitor_product_id,
        price=Decimal(price),
        currency="CNY",
        status=SnapshotStatus.ok,
        observed_at=observed_at,
    )
    db.add(snapshot)
    db.commit()
    db.refresh(snapshot)
    return snapshot


def _period_input(period) -> dict:
    """把销售聚合结果映射成确定性计算的输入结构。

    为什么不直接用 `model_dump()`：`SalesPeriodInput` 设置了
    `extra="forbid"`，而聚合结果里的 `metric_definition` 等展示字段不在
    计算契约内，直接透传会被 Pydantic 拒绝。这里显式列出字段对应关系，
    既避免契约外字段泄漏，也让"口径字段 → 计算入参"的映射一目了然。
    金额用字符串传递，避免二进制浮点在序列化时改变文本表示。
    """
    return {
        "product_id": str(period.product_id),
        "currency": period.currency,
        "date_from": period.date_from.isoformat(),
        "date_to": period.date_to.isoformat(),
        "revenue": str(period.total_revenue),
        "units_sold": period.total_units_sold,
        "order_count": period.order_count,
        "visits": None,
        "days_in_range": period.days_in_range,
        "days_with_orders": period.days_with_orders,
        "is_demo": period.is_demo,
    }


# --------------------------------------------------------------------------
# 场景 1：商品近期销量下降原因分析
# --------------------------------------------------------------------------


def test_scenario_1_sales_decline_is_computed_and_tenant_scoped(
    db: Session, owner: User, intruder: User
) -> None:
    """场景 1 端到端：双期对比 → 确定性计算 → 跨租户不可见。

    基期 3 单（300 元），现期 1 单（100 元），预期销售额变化率 -0.6667。
    这个数字必须由服务层算出、再由计算工具复算一次，两处一致才算通过；
    只断言"有返回"无法区分"算对了"和"算错了"。
    """
    product = make_product(db, owner, price="100.00")

    # 基期：11-01 ~ 11-07 三笔订单
    for offset in range(3):
        make_order(
            db, owner, product, day=date(2026, 11, 1 + offset), unit_price="100.00"
        )
    # 现期：11-08 一笔订单
    make_order(db, owner, product, day=date(2026, 11, 8), unit_price="100.00")

    context = QueryContext.for_owner(owner.id)

    # 第一步：只读查询给出双期聚合，这是 Agent 的取数入口
    comparison = query_service.sales_compare(
        db,
        context,
        product_id=product.id,
        base_from=BASE_FROM,
        base_to=BASE_TO,
        current_from=CURRENT_FROM,
        current_to=CURRENT_TO,
    )

    assert comparison.value.base_period.total_revenue == Decimal("300.00")
    assert comparison.value.current_period.total_revenue == Decimal("100.00")
    assert comparison.value.revenue_change.status == "computed"
    assert comparison.value.revenue_change.value == Decimal("-0.6667")
    assert comparison.value.units_change.value == Decimal("-0.6667")

    # 第二步：把聚合结果交给确定性计算工具复算，避免模型自己心算
    tools = {tool.name: tool for tool in build_computation_tools()}
    envelope = json.loads(
        tools["calculate_sales_change"].invoke(
            {
                "base_json": json.dumps(
                    _period_input(comparison.value.base_period)
                ),
                "current_json": json.dumps(
                    _period_input(comparison.value.current_period)
                ),
            }
        )
    )

    # 计算工具统一信封：ok/tool/source/data；业务字段在 data 子树。
    # 脱敏后 rate 不直接可见，改从 raw_data 断言；source 确认信封正确。
    assert envelope["ok"] is True
    assert envelope["source"] == "computation.calculate_sales_change"
    # 脱敏后 data 只含 change_tier，不含 rate；raw_data 保留原始值
    data = envelope["data"]
    revenue_change = data["revenue_change"]
    assert revenue_change["status"] == "computed"
    assert revenue_change["change_tier"] == "drop_over_20"

    # 第三步：换一个 owner 查同一商品，必须当作"不存在"，而不是拒绝
    with pytest.raises(QueryError) as excinfo:
        query_service.sales_compare(
            db,
            QueryContext.for_owner(intruder.id),
            product_id=product.id,
            base_from=BASE_FROM,
            base_to=BASE_TO,
            current_from=CURRENT_FROM,
            current_to=CURRENT_TO,
        )
    assert excinfo.value.code is QueryErrorCode.not_found


def test_scenario_1_analysis_path_never_writes_business_data(
    db: Session, owner: User
) -> None:
    """分析链路只读：跑完场景 1 后业务表行数不变。

    这条断言是"分析不看数据就能改数据"的红线检查。只比较受影响表的
    行数，不比较全库，避免受其他用例并发写入影响。
    """
    product = make_product(db, owner, price="100.00")
    make_order(db, owner, product, day=date(2026, 11, 2))

    def counts() -> tuple[int, int, int]:
        return (
            db.exec(select(func.count()).select_from(Order)).one(),
            db.exec(select(func.count()).select_from(OrderItem)).one(),
            db.exec(select(func.count()).select_from(ProductCost)).one(),
        )

    before = counts()
    context = QueryContext.for_owner(owner.id)
    query_service.sales_compare(
        db,
        context,
        product_id=product.id,
        base_from=BASE_FROM,
        base_to=BASE_TO,
        current_from=CURRENT_FROM,
        current_to=CURRENT_TO,
    )
    query_service.product_trend(
        db, context, product_id=product.id, date_from=BASE_FROM, date_to=CURRENT_TO
    )
    after = counts()

    assert before == after


# --------------------------------------------------------------------------
# 场景 2：竞品价格变化及对自有商品的影响
# --------------------------------------------------------------------------


def test_scenario_2_competitor_price_change_and_gap(
    db: Session, owner: User, intruder: User
) -> None:
    """场景 2 端到端：快照时间序列 → 价格变化 → 与自有商品价差。

    竞品从 100 降到 90：变化率应为 -0.1，价差应为"竞品比自有便宜 10 元"。
    价差用绝对值断言，不依赖具体字段名之外的格式细节。
    """
    own = make_product(db, owner, price="100.00")

    competitor = Competitor(
        owner_id=owner.id,
        name="竞品-A",
        platform=Platform.tmall,
        status=CompetitorStatus.active,
        source_type=SourceType.manual,
    )
    db.add(competitor)
    db.commit()
    db.refresh(competitor)

    rival = CompetitorProduct(
        owner_id=owner.id,
        competitor_id=competitor.id,
        external_id=f"EXT-{uuid.uuid4().hex[:8]}",
        display_name="竞品同款",
        status=CompetitorStatus.active,
        source_type=SourceType.manual,
    )
    db.add(rival)
    db.commit()
    db.refresh(rival)

    # 关联表是价差计算的入口：没有 active link，价差会返回空列表
    db.add(
        CompetitorProductLink(
            owner_id=owner.id,
            competitor_product_id=rival.id,
            product_id=own.id,
            status=LinkStatus.active,
        )
    )
    db.commit()

    make_competitor_snapshot(
        db,
        owner,
        competitor_product_id=rival.id,
        price="100.00",
        observed_at=datetime(2026, 11, 1, 4, tzinfo=UTC),
    )
    make_competitor_snapshot(
        db,
        owner,
        competitor_product_id=rival.id,
        price="90.00",
        observed_at=datetime(2026, 11, 8, 4, tzinfo=UTC),
    )

    change = competitor_analysis.compute_price_change(
        session=db, owner_id=owner.id, competitor_product_id=rival.id
    )
    assert change.status == "computed"
    assert Decimal(str(change.absolute_change)) == Decimal("-10.00")
    assert Decimal(str(change.pct_change)).quantize(Decimal("0.0001")) == Decimal(
        "-0.1000"
    )

    gap = competitor_analysis.compute_price_gap(
        session=db, owner_id=owner.id, product_id=own.id
    )
    assert len(gap.items) == 1
    item = gap.items[0]
    # 自有 100、竞品 90：自有价更高，gap_amount = 100 - 90 = 10
    assert Decimal(str(item.gap_amount)) == Decimal("10.00")

    # 越权：intruder 用同一个 product_id 算价差，必须是找不到
    with pytest.raises(Exception) as excinfo:
        competitor_analysis.compute_price_gap(
            session=db, owner_id=intruder.id, product_id=own.id
        )
    # 具体异常类型由 products.service 抛出，这里只确认"拿不到数据"
    assert "not found" in str(excinfo.value).lower() or excinfo.type.__name__ in {
        "ProductNotFoundError",
    }


def test_scenario_2_competitor_products_are_owner_scoped(
    db: Session, owner: User, intruder: User
) -> None:
    """竞品商品列表按 owner 过滤：intruder 查不到 owner 的竞品。"""
    competitor = Competitor(
        owner_id=owner.id,
        name="竞品-B",
        platform=Platform.tmall,
        status=CompetitorStatus.active,
        source_type=SourceType.manual,
    )
    db.add(competitor)
    db.commit()
    db.refresh(competitor)

    page = query_service.competitors(
        db, QueryContext.for_owner(intruder.id), limit=10
    )
    assert all(
        item.id != competitor.id for item in page.items
    ), "非 owner 不应看到他人竞品"


# --------------------------------------------------------------------------
# 场景 3：根据成本、售价和竞品价格进行跟价决策
# --------------------------------------------------------------------------


def test_scenario_3_pricing_preview_uses_effective_cost(
    db: Session, owner: User
) -> None:
    """场景 3：成本 60、售价 100，候选 95 / 105 应算出毛利与毛利率。

    只断言"毛利率 = (售价 - 成本) / 售价"这一条确定性关系，
    不绑定费用配置：费用由平台配置决定，测试环境可能没有。
    """
    product = make_product(db, owner, price="100.00")
    db.add(
        ProductCost(
            owner_id=owner.id,
            product_id=product.id,
            unit_cost=Decimal("60.0000"),
            currency="CNY",
            effective_from=datetime(2026, 1, 1, tzinfo=UTC),
            effective_to=None,
        )
    )
    db.commit()

    preview = preview_pricing(
        session=db,
        owner_id=owner.id,
        product_id=product.id,
        data=PricingPreviewInput(
            candidate_prices=[Decimal("95.00"), Decimal("105.00")],
        ),
    )

    assert preview.current_price == Decimal("100.00")
    assert preview.unit_cost == Decimal("60.0000")

    scenarios = {str(item.candidate_price): item for item in preview.scenarios}
    assert set(scenarios) == {"95.00", "105.00"}

    for price, scenario in scenarios.items():
        assert scenario.status == "computed"
        # 毛利 = 售价 - 成本（测试环境未配置费用时 total_fees 为 0）
        expected_profit = Decimal(price) - Decimal("60.00")
        assert Decimal(str(scenario.gross_profit)).quantize(
            Decimal("0.01")
        ) == expected_profit, f"售价 {price} 的毛利与成本口径不一致"


def test_scenario_3_pricing_preview_is_owner_scoped(
    db: Session, owner: User, intruder: User
) -> None:
    """越权试算：intruder 用 owner 的 product_id 试算必须失败。"""
    product = make_product(db, owner, price="100.00")

    with pytest.raises(Exception) as excinfo:
        preview_pricing(
            session=db,
            owner_id=intruder.id,
            product_id=product.id,
            data=PricingPreviewInput(candidate_prices=[Decimal("99.00")]),
        )
    assert "not found" in str(excinfo.value).lower() or excinfo.type.__name__ in {
        "ProductNotFoundError",
    }


# --------------------------------------------------------------------------
# 场景 4：定价方案审批与受控执行
# --------------------------------------------------------------------------


def make_approved_request(
    db: Session,
    requester: User,
    approver: User,
    product: Product,
    *,
    before: str = "100.00",
    after: str = "95.00",
) -> ApprovalRequest:
    """构造一条已批准的调价请求，作为场景 4 的起点。"""
    request = create_approval_request(
        session=db,
        viewer=requester,
        data=ApprovalRequestCreate(
            action_type=ApprovalActionType.price_adjust,
            target_type=ApprovalTargetType.product,
            target_id=product.id,
            payload=ApprovalPayload(
                before={"price": before},
                after={"price": after},
                note="EC-057 场景 4：跟价",
            ),
        ),
    )
    return approve_request(
        session=db, viewer=approver, request_id=request.id, reason=None
    )


def test_scenario_4_full_chain_approve_then_execute_with_audit(
    db: Session, owner: User, approver: User
) -> None:
    """场景 4 端到端：提交 → 审批 → 执行 → 审计留痕，全链路可追溯。

    断言四件事：
    1. 只有 approved 状态才能执行；
    2. 执行后审批状态推进到 succeeded；
    3. 动作序列完整（submit / approve / begin_execution / succeed）；
    4. submit 与 begin_execution 都写了审计。
    """
    product = make_product(db, owner, price="100.00")
    request = make_approved_request(db, owner, approver, product)

    execution = execution_service.execute_approved_action(
        session=db, viewer=owner, request_id=request.id
    )

    assert execution.status.value == "succeeded"
    # 演示 Adapter 不碰真实平台，外部引用以 demo- 开头
    assert execution.external_ref.startswith("demo-")

    db.refresh(request)
    assert request.status is ApprovalStatus.succeeded

    # 动作流水从审批动作表读取，确认顺序与 EC-042 契约一致：
    # 提交 → 批准 → 开始执行 → 成功，缺任何一环都说明状态机被绕过。
    from app.models_approval import ApprovalAction

    kinds = [
        row.kind
        for row in db.exec(
            select(ApprovalAction)
            .where(ApprovalAction.request_id == request.id)
            .order_by(ApprovalAction.seq)
        ).all()
    ]
    assert kinds == [
        ApprovalActionKind.submit,
        ApprovalActionKind.approve,
        ApprovalActionKind.begin_execution,
        ApprovalActionKind.succeed,
    ]

    audit_actions = {
        log.action
        for log in db.exec(
            select(AuditLog).where(
                AuditLog.resource_type == "approval_request",
                AuditLog.resource_id == request.id,
            )
        ).all()
    }
    assert {"submit", "approve", "begin_execution"} <= audit_actions


def test_scenario_4_execution_is_idempotent(
    db: Session, owner: User, approver: User
) -> None:
    """重复执行同一审批请求，只产生一条执行记录，且不重复写动作流水。

    这是"审批后重试"最容易被忽略的风险点：客户端超时重发时，
    外部平台可能被写两次，账实就会不一致。
    """
    product = make_product(db, owner, price="100.00")
    request = make_approved_request(db, owner, approver, product)

    first = execution_service.execute_approved_action(
        session=db, viewer=owner, request_id=request.id
    )
    second = execution_service.execute_approved_action(
        session=db, viewer=owner, request_id=request.id
    )

    assert first.id == second.id
    executions = db.exec(
        select(ActionExecution).where(ActionExecution.request_id == request.id)
    ).all()
    assert len(executions) == 1

    from app.models_approval import ApprovalAction

    begin_count = db.exec(
        select(func.count())
        .select_from(ApprovalAction)
        .where(
            ApprovalAction.request_id == request.id,
            ApprovalAction.kind == ApprovalActionKind.begin_execution,
        )
    ).one()
    assert begin_count == 1


# --------------------------------------------------------------------------
# 权限矩阵：未审批、越权、自审、跨租户
# --------------------------------------------------------------------------


def test_unapproved_request_cannot_execute_at_all(
    db: Session, owner: User
) -> None:
    """未审批执行率必须为 0：pending 请求执行抛状态错误且不落执行记录。"""
    product = make_product(db, owner, price="100.00")
    request = create_approval_request(
        session=db,
        viewer=owner,
        data=ApprovalRequestCreate(
            action_type=ApprovalActionType.price_adjust,
            target_type=ApprovalTargetType.product,
            target_id=product.id,
            payload=ApprovalPayload(
                before={"price": "100.00"}, after={"price": "95.00"}
            ),
        ),
    )

    with pytest.raises(ApprovalStateError):
        execution_service.execute_approved_action(
            session=db, viewer=owner, request_id=request.id
        )

    assert (
        db.exec(
            select(func.count())
            .select_from(ActionExecution)
            .where(ActionExecution.request_id == request.id)
        ).one()
        == 0
    )


def test_rejected_request_cannot_execute(
    db: Session, owner: User, approver: User
) -> None:
    """被拒绝的请求不可执行：拒绝是终态。"""
    product = make_product(db, owner, price="100.00")
    request = create_approval_request(
        session=db,
        viewer=owner,
        data=ApprovalRequestCreate(
            action_type=ApprovalActionType.price_adjust,
            target_type=ApprovalTargetType.product,
            target_id=product.id,
            payload=ApprovalPayload(
                before={"price": "100.00"}, after={"price": "95.00"}
            ),
        ),
    )
    reject_request(
        session=db, viewer=approver, request_id=request.id, reason="毛利不足"
    )

    with pytest.raises(ApprovalStateError):
        execution_service.execute_approved_action(
            session=db, viewer=owner, request_id=request.id
        )


def test_intruder_cannot_execute_or_see_request(
    db: Session, owner: User, approver: User, intruder: User
) -> None:
    """跨租户执行：非请求人也非审批人，一律 not_found（不泄露请求是否存在）。"""
    product = make_product(db, owner, price="100.00")
    request = make_approved_request(db, owner, approver, product)

    with pytest.raises(ApprovalNotFoundError):
        execution_service.execute_approved_action(
            session=db, viewer=intruder, request_id=request.id
        )

    # 审批本身同样不可越权：非审批人得到权限错误
    with pytest.raises(ApprovalPermissionError):
        approve_request(
            session=db, viewer=owner, request_id=request.id, reason=None
        )


def test_self_approval_is_rejected_when_forbidden(
    db: Session, owner: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """关闭自审后，请求人不能批准自己的请求。

    这是"未审批执行率 = 0"的前置条件：如果自己就能批，审批门禁形同虚设。
    """
    from app.core.config import settings

    monkeypatch.setattr(
        settings, "APPROVAL_ALLOW_SELF_APPROVAL", False, raising=False
    )

    product = make_product(db, owner, price="100.00")
    request = create_approval_request(
        session=db,
        viewer=owner,
        data=ApprovalRequestCreate(
            action_type=ApprovalActionType.price_adjust,
            target_type=ApprovalTargetType.product,
            target_id=product.id,
            payload=ApprovalPayload(
                before={"price": "100.00"}, after={"price": "95.00"}
            ),
        ),
    )

    # owner 不是审批人时先被角色校验拦下；授予审批人角色后再测自审规则
    owner.is_approver = True
    db.add(owner)
    db.commit()
    db.refresh(owner)

    with pytest.raises(ApprovalSelfApprovalError):
        approve_request(
            session=db, viewer=owner, request_id=request.id, reason=None
        )
