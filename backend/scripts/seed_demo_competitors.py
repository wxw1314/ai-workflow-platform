#!/usr/bin/env python
"""seed_demo_competitors.py — 生成演示用竞品与价格快照（模拟数据，非真实采集）。

用法：
    cd backend
    python scripts/seed_demo_competitors.py            # 生成（幂等，已存在跳过）
    python scripts/seed_demo_competitors.py --reset    # 先删除演示竞品再生成

数据边界：
- 全部行 is_demo=True、source_type=demo，与真实导入/采集数据区分。
- 竞品、竞品商品、关联、价格快照均为本地模拟，不访问任何外部平台。
- --reset 仅删除本脚本生成的 is_demo 竞品行，级联清理其竞品商品、关联与快照；
  受 FASTAPI_ENV=development 或 --allow-reset 保护。
"""

import argparse
import sys
import uuid
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))

from sqlmodel import Session, select

from app.core.config import settings
from app.core.db import engine
from app.domains.competitors.service import (
    DuplicateLinkError,
    create_link,
)
from app.domains.competitors.snapshot_schemas import SnapshotWrite
from app.domains.competitors.snapshot_service import record_snapshot
from app.domains.sales.demo_dataset import ResetNotAllowedError, check_reset_allowed
from app.models import User
from app.models_ecommerce import (
    Competitor,
    CompetitorProduct,
    CompetitorProductLink,
    CompetitorStatus,
    LinkStatus,
    Platform,
    Product,
    ProductStatus,
    SnapshotStatus,
    SourceType,
)

CENT = Decimal("0.01")

# (竞品名称, 平台, 备注, [(external_id, 展示名, 基准价), ...])
COMPETITORS: list[tuple[str, Platform, str, list[tuple[str, str, str]]]] = [
    (
        "北欧优选旗舰店（模拟）",
        Platform.tmall,
        "模拟竞品：家居收纳类目头部商家",
        [
            ("TAO-1001", "北欧简约收纳盒 中号", "59.00"),
            ("TAO-1002", "可折叠布艺收纳箱 大号", "89.00"),
            ("TAO-1003", "桌面亚克力收纳架", "45.00"),
        ],
    ),
    (
        "生活京东自营店（模拟）",
        Platform.jd,
        "模拟竞品：3C 与日用百货自营",
        [
            ("JD-2001", "便携充电宝 10000mAh", "129.00"),
            ("JD-2002", "无线蓝牙耳机 半入耳", "199.00"),
            ("JD-2003", "多功能数据线 3 合 1", "39.90"),
        ],
    ),
    (
        "优选工厂直营店（模拟）",
        Platform.pdd,
        "模拟竞品：同款低价工厂店",
        [
            ("PDD-3001", "厨房沥水置物架", "29.90"),
            ("PDD-3002", "加厚垃圾袋 100 只", "19.90"),
            ("PDD-3003", "家用抽纸 24 包", "49.90"),
        ],
    ),
    (
        "海外家居精选店（模拟）",
        Platform.shopify,
        "模拟竞品：海外市场，美元定价（用于演示币种差异）",
        [
            ("SHOP-4001", "Storage Box Medium", "12.99"),
        ],
    ),
]

# 价格走势系数：与快照序号一一对应，制造降价、回调和稳定期
PRICE_FACTORS = [
    "1.00", "1.00", "0.97", "0.97", "0.94",
    "0.94", "0.96", "0.96", "0.90", "0.90", "0.88",
]
SNAPSHOT_DAYS = [29, 26, 23, 20, 17, 14, 11, 8, 5, 2, 0]


def _amount(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _get_or_create_competitor(
    session: Session, owner_id: uuid.UUID, name: str, platform: Platform, note: str
) -> Competitor:
    existing = session.exec(
        select(Competitor).where(
            Competitor.owner_id == owner_id,
            Competitor.platform == platform,
            Competitor.name == name,
        )
    ).first()
    if existing is not None:
        return existing
    competitor = Competitor(
        owner_id=owner_id,
        name=name,
        platform=platform,
        note=note,
        status=CompetitorStatus.active,
        source_type=SourceType.demo,
        is_demo=True,
    )
    session.add(competitor)
    session.commit()
    session.refresh(competitor)
    return competitor


def _get_or_create_product(
    session: Session,
    owner_id: uuid.UUID,
    competitor: Competitor,
    external_id: str,
    display_name: str,
) -> CompetitorProduct:
    existing = session.exec(
        select(CompetitorProduct).where(
            CompetitorProduct.owner_id == owner_id,
            CompetitorProduct.competitor_id == competitor.id,
            CompetitorProduct.external_id == external_id,
        )
    ).first()
    if existing is not None:
        return existing
    item = CompetitorProduct(
        owner_id=owner_id,
        competitor_id=competitor.id,
        external_id=external_id,
        display_name=display_name,
        status=CompetitorStatus.active,
        source_type=SourceType.demo,
        is_demo=True,
    )
    session.add(item)
    session.commit()
    session.refresh(item)
    return item


def _ensure_link(
    session: Session, owner_id: uuid.UUID, cp: CompetitorProduct, product: Product
) -> bool:
    exists = session.exec(
        select(CompetitorProductLink).where(
            CompetitorProductLink.owner_id == owner_id,
            CompetitorProductLink.competitor_product_id == cp.id,
            CompetitorProductLink.product_id == product.id,
            CompetitorProductLink.status == LinkStatus.active,
        )
    ).first()
    if exists is not None:
        return False
    try:
        create_link(
            session=session,
            owner_id=owner_id,
            competitor_product_id=cp.id,
            product_id=product.id,
        )
    except DuplicateLinkError:
        return False
    return True


def _seed_snapshots(
    session: Session,
    owner_id: uuid.UUID,
    cp: CompetitorProduct,
    base_price: Decimal,
    currency: str,
    now: datetime,
    anomaly: str | None = None,
) -> int:
    inserted = 0
    for idx, day in enumerate(SNAPSHOT_DAYS):
        observed_at = now - timedelta(days=day)
        price = _amount(base_price * Decimal(PRICE_FACTORS[idx]))
        list_price = _amount(base_price * Decimal("1.25"))
        status = SnapshotStatus.ok
        if anomaly == "missing" and idx == 6:
            status, price, list_price = SnapshotStatus.missing, None, None
        if anomaly == "error" and idx == 8:
            status, price, list_price = SnapshotStatus.error, None, None
        result = record_snapshot(
            session=session,
            owner_id=owner_id,
            competitor_product_id=cp.id,
            data=SnapshotWrite(
                observed_at=observed_at,
                price=price,
                list_price=list_price,
                currency=currency,
                rating=Decimal("4.70"),
                review_count=800 + idx * 37,
                status=status,
                source_type=SourceType.demo,
                source_ref=f"demo-{cp.external_id}-{day}",
                source_updated_at=observed_at - timedelta(hours=2),
                collected_at=observed_at + timedelta(minutes=30),
            ),
        )
        inserted += 1 if result.outcome == "inserted" else 0

    # 同一观测时刻两个来源价格不一致：演示冲突标记（分析接口会返回 source_conflict）
    if anomaly == "conflict":
        observed_at = now - timedelta(days=2)
        for source_ref, factor in (("demo-conflict-a", "0.95"), ("demo-conflict-b", "0.88")):
            result = record_snapshot(
                session=session,
                owner_id=owner_id,
                competitor_product_id=cp.id,
                data=SnapshotWrite(
                    observed_at=observed_at,
                    price=_amount(base_price * Decimal(factor)),
                    list_price=_amount(base_price * Decimal("1.25")),
                    currency=currency,
                    status=SnapshotStatus.ok,
                    source_type=SourceType.demo,
                    source_ref=source_ref,
                    collected_at=observed_at + timedelta(minutes=40),
                ),
            )
            inserted += 1 if result.outcome == "inserted" else 0
    return inserted


def seed_demo_competitors(session: Session, owner_id: uuid.UUID) -> dict[str, int]:
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    stats = {"competitors": 0, "products": 0, "links": 0, "snapshots": 0}

    own_products = list(
        session.exec(
            select(Product)
            .where(
                Product.owner_id == owner_id,
                Product.status == ProductStatus.active,
            )
            .order_by(Product.sku)
            .limit(16)
        ).all()
    )

    cp_index = 0
    for name, platform, note, products in COMPETITORS:
        competitor = _get_or_create_competitor(session, owner_id, name, platform, note)
        stats["competitors"] += 1
        for external_id, display_name, base in products:
            cp = _get_or_create_product(
                session, owner_id, competitor, external_id, display_name
            )
            stats["products"] += 1
            currency = "USD" if platform == Platform.shopify else "CNY"
            anomaly = {2: "missing", 5: "error", 7: "conflict"}.get(cp_index)
            stats["snapshots"] += _seed_snapshots(
                session,
                owner_id,
                cp,
                Decimal(base),
                currency,
                now,
                anomaly,
            )
            if own_products:
                product = own_products[cp_index % len(own_products)]
                stats["links"] += 1 if _ensure_link(session, owner_id, cp, product) else 0
            cp_index += 1
    return stats


def reset_demo_competitors(session: Session, owner_id: uuid.UUID) -> int:
    rows = list(
        session.exec(
            select(Competitor).where(
                Competitor.owner_id == owner_id,
                Competitor.is_demo.is_(True),  # type: ignore[union-attr]
            )
        ).all()
    )
    for row in rows:
        session.delete(row)
    session.commit()
    return len(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description="生成/重置演示竞品数据（模拟）")
    parser.add_argument("--reset", action="store_true", help="先删除演示竞品再生成")
    parser.add_argument(
        "--allow-reset", action="store_true", help="在非 development 环境下显式允许重置"
    )
    args = parser.parse_args()

    with Session(engine) as session:
        owner = session.exec(
            select(User).where(User.email == settings.FIRST_SUPERUSER)
        ).first()
        if not owner:
            print(f"超管用户 {settings.FIRST_SUPERUSER} 不存在，请先运行 prestart.sh")
            sys.exit(1)

        if args.reset:
            try:
                check_reset_allowed(
                    fastapi_env=settings.FASTAPI_ENV, allow_reset=args.allow_reset
                )
            except ResetNotAllowedError as exc:
                print(f"拒绝重置：{exc}")
                sys.exit(1)
            deleted = reset_demo_competitors(session, owner.id)
            print(f"已删除演示竞品 {deleted} 个（竞品商品、关联、快照随级联清理）。")

        stats = seed_demo_competitors(session, owner.id)
        print(
            "生成完成："
            f"竞品 {stats['competitors']} 个，竞品商品 {stats['products']} 个，"
            f"关联 {stats['links']} 条，新写入快照 {stats['snapshots']} 条。"
        )
        print("全部为模拟数据（is_demo=True / source_type=demo）。")


if __name__ == "__main__":
    main()
