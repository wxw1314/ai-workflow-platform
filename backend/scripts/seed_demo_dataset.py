#!/usr/bin/env python
"""seed_demo_dataset.py — 一条命令生成/重置演示数据集（EC-016）。

用法：
    cd backend
    python scripts/seed_demo_dataset.py            # 生成（幂等，已存在跳过）
    python scripts/seed_demo_dataset.py --reset    # 先删除 demo 数据再生成

重置保护：仅当 FASTAPI_ENV=development 或显式传 --allow-reset 时允许 --reset。
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))

from sqlmodel import Session, select

from app.core.config import settings
from app.core.db import engine
from app.domains.sales.demo_dataset import (
    ResetNotAllowedError,
    check_reset_allowed,
    reset_demo_dataset,
    seed_demo_dataset,
)
from app.models import User


def main() -> None:
    parser = argparse.ArgumentParser(description='生成/重置 EC-016 演示数据集')
    parser.add_argument('--reset', action='store_true', help='先删除已有 demo 数据再生成')
    parser.add_argument(
        '--allow-reset',
        action='store_true',
        help='在非 development 环境下显式允许重置',
    )
    args = parser.parse_args()

    with Session(engine) as session:
        owner = session.exec(
            select(User).where(User.email == settings.FIRST_SUPERUSER)
        ).first()
        if not owner:
            print(f'超管用户 {settings.FIRST_SUPERUSER} 不存在，请先运行 prestart.sh')
            sys.exit(1)

        if args.reset:
            try:
                check_reset_allowed(
                    fastapi_env=settings.FASTAPI_ENV, allow_reset=args.allow_reset
                )
            except ResetNotAllowedError as exc:
                print(f'拒绝重置：{exc}')
                sys.exit(1)
            stats = reset_demo_dataset(session, owner.id)
            print(
                f'重置完成：删除订单 {stats["orders"]} 条，促销 {stats["promotions"]} 个，'
                f'商品 {stats["products"]} 个（指标、库存、明细随级联清理）。'
            )

        stats = seed_demo_dataset(session, owner.id)
        print(
            f'生成完成：商品 {stats["products"]}/{20}，订单 {stats["orders"]}/{300}，'
            f'明细 {stats["order_items"]}，日指标 {stats["metrics"]}，'
            f'库存 {stats["inventory"]}，促销 {stats["promotions"]}/{4}。'
        )
        print('所有演示数据均带 is_demo=True、source_type=demo。')


if __name__ == '__main__':
    main()
