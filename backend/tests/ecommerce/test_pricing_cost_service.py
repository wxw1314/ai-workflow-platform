"""EC-040 定价成本查询 Service 专项测试。

覆盖：
- product_costs 生效版本选择（单版本、多版本、边界日期、无版本）
- pricing_fee_configs 费用加载（平台级、商品级、混合、空）
- owner 隔离（跨租户不可见）
- 结果组装为 PricingInput 所需的 FeeInput 列表
- 数据库约束：重复费用去重（含 NULL 平台级）、label 区分、版本区分、
  租户与商品的复合外键一致性

依赖数据库 fixture；使用项目既有 conftest db/session 机制。
"""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from app.domains.pricing.cost_service import (
    CostNotFoundError,
    get_effective_cost,
    load_fee_configs,
)
from app.domains.pricing.schemas import FeeInput
from app.models import User
from app.models_ecommerce import (
    Platform,
    PricingFeeConfig,
    Product,
    ProductCost,
    ProductStatus,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def owner(db: Session) -> User:
    user = User(
        email=f"pricing-test-{uuid.uuid4().hex[:8]}@test.local",
        hashed_password="x",
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@pytest.fixture()
def other_owner(db: Session) -> User:
    user = User(
        email=f"pricing-other-{uuid.uuid4().hex[:8]}@test.local",
        hashed_password="x",
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@pytest.fixture()
def product(db: Session, owner: User) -> Product:
    p = Product(
        owner_id=owner.id,
        sku="TEST-001",
        platform=Platform.tmall,
        title="测试商品",
        status=ProductStatus.active,
        list_price=Decimal("100.00"),
        currency="CNY",
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    return p


def _make_cost(
    db: Session,
    owner: User,
    product: Product,
    unit_cost: Decimal,
    effective_from: datetime,
    effective_to: datetime | None = None,
) -> ProductCost:
    db.refresh(owner)
    db.refresh(product)
    cost = ProductCost(
        owner_id=owner.id,
        product_id=product.id,
        unit_cost=unit_cost,
        currency="CNY",
        effective_from=effective_from,
        effective_to=effective_to,
    )
    db.add(cost)
    db.commit()
    db.refresh(cost)
    return cost


def _make_fee(
    db: Session,
    owner: User,
    product_id: uuid.UUID | None,
    platform: Platform | None,
    fee_type: str,
    rate: Decimal | None = None,
    fixed_amount: Decimal | None = None,
    fee_currency: str | None = None,
    source_note: str = "测试费用",
    label: str | None = None,
    effective_from: datetime | None = None,
    effective_to: datetime | None = None,
) -> PricingFeeConfig:
    db.refresh(owner)
    cfg = PricingFeeConfig(
        owner_id=owner.id,
        product_id=product_id,
        platform=platform,
        fee_type=fee_type,
        rate=rate,
        fixed_amount=fixed_amount,
        fee_currency=fee_currency,
        label=label,
        source_note=source_note,
        effective_from=effective_from or datetime(2026, 1, 1, tzinfo=UTC),
        effective_to=effective_to,
    )
    db.add(cfg)
    db.commit()
    db.refresh(cfg)
    return cfg


# ---------------------------------------------------------------------------
# get_effective_cost 测试
# ---------------------------------------------------------------------------


def test_get_effective_cost_single_version(db: Session, owner: User, product: Product):
    """单个生效版本：返回当前有效的成本。"""
    _make_cost(db, owner, product, Decimal("50.0000"), datetime(2026, 1, 1, tzinfo=UTC))
    cost = get_effective_cost(
        session=db,
        owner_id=owner.id,
        product_id=product.id,
        as_of=datetime(2026, 12, 1, tzinfo=UTC),
    )
    assert cost is not None
    assert cost.unit_cost == Decimal("50.0000")


def test_get_effective_cost_selects_active_version(db: Session, owner: User, product: Product):
    """多版本：返回 as_of 时间点对应的生效版本（effective_from <= as_of < effective_to）。"""
    _make_cost(
        db, owner, product, Decimal("40.0000"),
        datetime(2026, 1, 1, tzinfo=UTC),
        datetime(2026, 7, 1, tzinfo=UTC),
    )
    _make_cost(
        db, owner, product, Decimal("55.0000"),
        datetime(2026, 7, 1, tzinfo=UTC),
    )
    # 旧版本区间内
    old = get_effective_cost(
        session=db,
        owner_id=owner.id,
        product_id=product.id,
        as_of=datetime(2026, 3, 1, tzinfo=UTC),
    )
    assert old is not None
    assert old.unit_cost == Decimal("40.0000")
    # 新版本区间内
    new = get_effective_cost(
        session=db,
        owner_id=owner.id,
        product_id=product.id,
        as_of=datetime(2026, 9, 1, tzinfo=UTC),
    )
    assert new is not None
    assert new.unit_cost == Decimal("55.0000")


def test_get_effective_cost_no_version_raises(db: Session, owner: User, product: Product):
    """无生效版本：抛 CostNotFoundError，不返回 None 也不猜测。"""
    with pytest.raises(CostNotFoundError):
        get_effective_cost(
            session=db,
            owner_id=owner.id,
            product_id=product.id,
            as_of=datetime(2026, 12, 1, tzinfo=UTC),
        )


def test_get_effective_cost_cross_tenant_not_visible(
    db: Session, owner: User, other_owner: User, product: Product
):
    """跨租户不可见：用 other_owner.id 查询时抛 CostNotFoundError。"""
    _make_cost(db, owner, product, Decimal("50.0000"), datetime(2026, 1, 1, tzinfo=UTC))
    with pytest.raises(CostNotFoundError):
        get_effective_cost(
            session=db,
            owner_id=other_owner.id,
            product_id=product.id,
            as_of=datetime(2026, 12, 1, tzinfo=UTC),
        )


def test_get_effective_cost_boundary_date(db: Session, owner: User, product: Product):
    """effective_from 当天应包含（[from, to)）。"""
    t = datetime(2026, 6, 1, tzinfo=UTC)
    _make_cost(db, owner, product, Decimal("60.0000"), t, datetime(2026, 7, 1, tzinfo=UTC))
    cost = get_effective_cost(
        session=db,
        owner_id=owner.id,
        product_id=product.id,
        as_of=t,
    )
    assert cost is not None
    assert cost.unit_cost == Decimal("60.0000")


# ---------------------------------------------------------------------------
# load_fee_configs 测试
# ---------------------------------------------------------------------------


def test_load_fee_configs_product_level(db: Session, owner: User, product: Product):
    """商品级费用：product_id 匹配，返回对应 FeeInput。"""
    _make_fee(
        db, owner, product.id, None,
        "platform_commission", rate=Decimal("0.05"),
        source_note="天猫佣金",
    )
    fees = load_fee_configs(
        session=db,
        owner_id=owner.id,
        product_id=product.id,
        platform=Platform.tmall,
        as_of=datetime(2026, 12, 1, tzinfo=UTC),
    )
    assert len(fees) == 1
    assert fees[0].fee_type.value == "platform_commission"
    assert fees[0].rate == Decimal("0.05")
    assert isinstance(fees[0], FeeInput)


def test_load_fee_configs_platform_level(db: Session, owner: User, product: Product):
    """平台级费用（product_id=None）：platform 匹配时返回。"""
    _make_fee(
        db, owner, None, Platform.tmall,
        "tax", rate=Decimal("0.13"),
        source_note="平台税率",
    )
    fees = load_fee_configs(
        session=db,
        owner_id=owner.id,
        product_id=product.id,
        platform=Platform.tmall,
        as_of=datetime(2026, 12, 1, tzinfo=UTC),
    )
    assert len(fees) == 1
    assert fees[0].fee_type.value == "tax"


def test_load_fee_configs_mixed(db: Session, owner: User, product: Product):
    """同时有商品级和平台级费用：全部返回（叠加）。"""
    _make_fee(db, owner, product.id, None, "platform_commission", rate=Decimal("0.05"), source_note="佣金")
    _make_fee(db, owner, None, Platform.tmall, "tax", rate=Decimal("0.13"), source_note="税")
    fees = load_fee_configs(
        session=db,
        owner_id=owner.id,
        product_id=product.id,
        platform=Platform.tmall,
        as_of=datetime(2026, 12, 1, tzinfo=UTC),
    )
    assert len(fees) == 2


def test_load_fee_configs_empty(db: Session, owner: User, product: Product):
    """无配置：返回空列表，不报错。"""
    fees = load_fee_configs(
        session=db,
        owner_id=owner.id,
        product_id=product.id,
        platform=Platform.tmall,
        as_of=datetime(2026, 12, 1, tzinfo=UTC),
    )
    assert fees == []


def test_load_fee_configs_expired_not_returned(db: Session, owner: User, product: Product):
    """已失效的配置（effective_to < as_of）不返回。"""
    _make_fee(
        db, owner, product.id, None, "shipping",
        fixed_amount=Decimal("8.00"), fee_currency="CNY",
        source_note="运费",
        effective_from=datetime(2026, 1, 1, tzinfo=UTC),
        effective_to=datetime(2026, 6, 1, tzinfo=UTC),
    )
    fees = load_fee_configs(
        session=db,
        owner_id=owner.id,
        product_id=product.id,
        platform=Platform.tmall,
        as_of=datetime(2026, 12, 1, tzinfo=UTC),
    )
    assert fees == []


def test_load_fee_configs_cross_tenant_isolated(
    db: Session, owner: User, other_owner: User, product: Product
):
    """跨租户费用不可见：other_owner 的配置不出现在 owner 结果中。"""
    _make_fee(
        db, other_owner, None, Platform.tmall, "tax",
        rate=Decimal("0.10"), source_note="他人税率",
    )
    fees = load_fee_configs(
        session=db,
        owner_id=owner.id,
        product_id=product.id,
        platform=Platform.tmall,
        as_of=datetime(2026, 12, 1, tzinfo=UTC),
    )
    assert fees == []


# ---------------------------------------------------------------------------
# 约束测试：去重与租户一致性
# ---------------------------------------------------------------------------


def test_duplicate_fee_config_rejected(db: Session, owner: User, product: Product):
    """同一 owner/商品/平台/费用类型/label/生效时间的重复配置被数据库拒绝。

    防止重复提交（双击、重试、脚本重跑）把同一笔费用叠加两次，
    从而静默低估毛利。
    """
    kwargs = {
        "product_id": product.id,
        "platform": Platform.tmall,
        "fee_type": "platform_commission",
        "rate": Decimal("0.05"),
        "label": "天猫佣金",
        "source_note": "平台佣金 5%",
    }
    _make_fee(db, owner, **kwargs)
    with pytest.raises(IntegrityError):
        _make_fee(db, owner, **kwargs)
    db.rollback()


def test_duplicate_platform_level_fee_rejected(db: Session, owner: User):
    """平台级费用（product_id 为 NULL）的重复配置同样被拒绝。

    普通唯一约束把多个 NULL 视为互不相同，这里必须用 NULLS NOT DISTINCT，
    否则平台级费用可以无限重复写入。
    """
    kwargs = {
        "product_id": None,
        "platform": Platform.tmall,
        "fee_type": "tax",
        "rate": Decimal("0.13"),
        "label": "平台税",
        "source_note": "平台税率 13%",
    }
    _make_fee(db, owner, **kwargs)
    with pytest.raises(IntegrityError):
        _make_fee(db, owner, **kwargs)
    db.rollback()


def test_different_label_allowed(db: Session, owner: User, product: Product):
    """同商品同类型但 label 不同：允许并存，计算时叠加。"""
    _make_fee(
        db, owner, product.id, Platform.tmall, "platform_commission",
        rate=Decimal("0.05"), source_note="佣金-A",
    )
    # _make_fee 未传 label，两行 label 均为 None → 会被去重拦截
    # 因此显式插入两条 label 不同的配置
    db.add(
        PricingFeeConfig(
            owner_id=owner.id,
            product_id=product.id,
            platform=Platform.tmall,
            fee_type="platform_commission",
            rate=Decimal("0.03"),
            label="活动佣金",
            source_note="佣金-B",
            effective_from=datetime(2026, 1, 1, tzinfo=UTC),
        )
    )
    db.add(
        PricingFeeConfig(
            owner_id=owner.id,
            product_id=product.id,
            platform=Platform.tmall,
            fee_type="platform_commission",
            rate=Decimal("0.02"),
            label="基础佣金",
            source_note="佣金-C",
            effective_from=datetime(2026, 1, 1, tzinfo=UTC),
        )
    )
    db.commit()

    fees = load_fee_configs(
        session=db,
        owner_id=owner.id,
        product_id=product.id,
        platform=Platform.tmall,
        as_of=datetime(2026, 12, 1, tzinfo=UTC),
    )
    labels = {f.source_note for f in fees}
    assert "佣金-B" in labels
    assert "佣金-C" in labels


def test_different_effective_from_allowed(db: Session, owner: User, product: Product):
    """同键但生效时间不同：允许并存，表示费用的历史版本。"""
    _make_fee(
        db, owner, product.id, Platform.tmall, "shipping",
        fixed_amount=Decimal("8.00"), fee_currency="CNY",
        source_note="运费 8 元",
        effective_from=datetime(2026, 1, 1, tzinfo=UTC),
    )
    _make_fee(
        db, owner, product.id, Platform.tmall, "shipping",
        fixed_amount=Decimal("10.00"), fee_currency="CNY",
        source_note="运费 10 元",
        effective_from=datetime(2026, 6, 1, tzinfo=UTC),
    )
    # 两个版本都不应报错
    fees = load_fee_configs(
        session=db,
        owner_id=owner.id,
        product_id=product.id,
        platform=Platform.tmall,
        as_of=datetime(2026, 12, 1, tzinfo=UTC),
    )
    assert len(fees) == 2


def test_cross_tenant_product_reference_rejected(
    db: Session, other_owner: User, product: Product
):
    """费用行声明的 owner 必须与所引用商品的 owner 一致（复合外键）。

    product 属于 owner；用 other_owner 的身份插入指向该商品的费用行应被拒绝，
    防止出现「owner 是 A、商品属于 B」的脏数据。
    """
    with pytest.raises(IntegrityError):
        db.add(
            PricingFeeConfig(
                owner_id=other_owner.id,
                product_id=product.id,
                platform=Platform.tmall,
                fee_type="tax",
                rate=Decimal("0.13"),
                source_note="跨租户税率",
                effective_from=datetime(2026, 1, 1, tzinfo=UTC),
            )
        )
        db.commit()
    db.rollback()
