"""删除 uploads 目录中没有数据库记录的孤儿文件。

默认只打印将删除的文件；传 --apply 才真正删除。

用法：
    cd backend
    python scripts/cleanup_orphan_files.py           # dry-run
    python scripts/cleanup_orphan_files.py --apply   # 实际删除
"""

import argparse
import sys
from pathlib import Path

from sqlmodel import Session, select

from app.core.db import engine
from app.models import Document

BACKEND_ROOT = Path(__file__).resolve().parents[1]
UPLOAD_ROOT = BACKEND_ROOT / "uploads"


def find_orphans(session: Session) -> list[Path]:
    if not UPLOAD_ROOT.exists():
        return []

    known_names = {
        Path(storage_path).name
        for storage_path in session.exec(select(Document.storage_path)).all()
    }

    orphans = []

    for file_path in UPLOAD_ROOT.rglob("*"):
        if file_path.is_file() and file_path.name not in known_names:
            orphans.append(file_path)

    return orphans


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="实际删除孤儿文件，默认只列出",
    )
    args = parser.parse_args()

    with Session(engine) as session:
        orphans = find_orphans(session)

    if not orphans:
        print("没有发现孤儿文件。")
        return 0

    removed = 0

    for file_path in orphans:
        print(f"{'删除' if args.apply else '将删除'}: {file_path}")
        if args.apply:
            file_path.unlink()
            removed += 1

    if args.apply:
        print(f"已删除 {removed} 个文件。")
    else:
        print(f"共 {len(orphans)} 个孤儿文件，使用 --apply 执行删除。")

    return 0


if __name__ == "__main__":
    sys.exit(main())
