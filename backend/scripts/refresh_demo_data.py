#!/usr/bin/env python
"""追加近期演示数据：默认预览，--apply 才提交；不支持删除或重置。"""

import argparse
import json
from datetime import UTC, datetime

from sqlmodel import Session, select

from app.core.config import settings
from app.core.db import engine
from app.domains.sales.demo_refresh import refresh_demo_data
from app.models import User


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply", action="store_true", help="提交新增演示数据；默认回滚预览"
    )
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--seed", type=int, default=20261216)
    args = parser.parse_args()
    with Session(engine) as session:
        # 与原有 seed 入口保持一致，仅处理已配置的演示所属账号，不遍历其他用户。
        owner = session.exec(
            select(User).where(User.email == settings.FIRST_SUPERUSER)
        ).one()
        stats = refresh_demo_data(
            session=session,
            owner_id=owner.id,
            now=datetime.now(UTC),
            days=args.days,
            seed=args.seed,
            timezone=settings.SHOP_TIMEZONE,
        )
        if args.apply:
            session.commit()
        else:
            session.rollback()
        print(json.dumps({"applied": args.apply, **stats}, ensure_ascii=False))


if __name__ == "__main__":
    main()
