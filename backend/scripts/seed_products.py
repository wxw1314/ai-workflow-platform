#!/usr/bin/env python
"""seed_products.py — 向超管账户插入 100 条演示商品数据（is_demo=True）。

用法：
    cd backend
    python scripts/seed_products.py

重复运行安全：已存在的 (owner_id, platform, sku) 跳过，不报错。
"""

import sys
from pathlib import Path

# 把 backend/ 加入 sys.path，使 app.* 可导入
sys.path.insert(0, str(Path(__file__).parents[1]))

from decimal import Decimal
from sqlmodel import Session, select

from app.core.db import engine
from app.core.config import settings
from app.models import User
from app.models_ecommerce import Platform, Product, ProductStatus, SourceType

PLATFORMS = [
    Platform.taobao,
    Platform.tmall,
    Platform.jd,
    Platform.pdd,
    Platform.douyin,
]

CATEGORIES = ["服装", "鞋靴", "家居", "数码", "美妆", "食品", "运动", "玩具", "图书", "母婴"]

TITLES_TMPL = [
    "经典款{cat}精选",
    "新款{cat}爆款",
    "高品质{cat}热销",
    "限量版{cat}好物",
    "日常{cat}推荐",
]


def main() -> None:
    with Session(engine) as session:
        owner = session.exec(
            select(User).where(User.email == settings.FIRST_SUPERUSER)
        ).first()
        if not owner:
            print(f"超管用户 {settings.FIRST_SUPERUSER} 不存在，请先运行 prestart.sh")
            sys.exit(1)

        inserted = 0
        skipped = 0

        for i in range(100):
            platform = PLATFORMS[i % len(PLATFORMS)]
            category = CATEGORIES[i % len(CATEGORIES)]
            sku = f"DEMO-{platform.value.upper()}-{i + 1:04d}"
            title_tmpl = TITLES_TMPL[i % len(TITLES_TMPL)]
            title = title_tmpl.format(cat=category)
            list_price = Decimal(str(round(29.9 + i * 9.9, 2)))

            existing = session.exec(
                select(Product).where(
                    Product.owner_id == owner.id,
                    Product.platform == platform,
                    Product.sku == sku,
                )
            ).first()
            if existing:
                skipped += 1
                continue

            product = Product(
                owner_id=owner.id,
                sku=sku,
                platform=platform,
                title=title,
                category=category,
                list_price=list_price,
                currency="CNY",
                status=ProductStatus.active,
                source_type=SourceType.demo,
                is_demo=True,
            )
            session.add(product)
            inserted += 1

        session.commit()
        print(f"完成：插入 {inserted} 条，跳过 {skipped} 条（已存在）。")


if __name__ == "__main__":
    main()
