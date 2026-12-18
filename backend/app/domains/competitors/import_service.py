"""竞品 CSV 导入 Service（EC-023）。

CSV 内容一律视为不可信数据：不落盘、内存解析；拒绝二进制伪装、NUL 字节、
非 UTF-8 编码；文本字段拒绝公式前缀；回显内容截断并转义。
有效行通过 record_snapshot 写入，不直接写 competitor_snapshots。
Service 不依赖 FastAPI。
"""

import csv
import hashlib
import io
import re
import uuid
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from pydantic import ValidationError
from sqlmodel import Session, func, select

from app.domains.competitors.import_schemas import (
    MAX_COLUMNS,
    MAX_ECHO_LENGTH,
    MAX_FILE_BYTES,
    MAX_ROWS,
    REQUIRED_COLUMNS,
    ROW_INSERTED,
    ROW_REJECTED,
    ROW_SKIPPED,
    ROW_VALID,
    TEMPLATE_COLUMNS,
    CompetitorImportReport,
    ImportRowResult,
)
from app.domains.competitors.service import ArchivedTargetError, get_competitor
from app.domains.competitors.snapshot_schemas import SnapshotWrite
from app.domains.competitors.snapshot_service import (
    FUTURE_TOLERANCE,
    FutureObservationError,
    record_snapshot,
)
from app.models_ecommerce import (
    CompetitorImportBatch,
    CompetitorProduct,
    CompetitorStatus,
    SnapshotStatus,
    SourceType,
)

DEFAULT_SOURCE_REF = "csv"
MAX_BATCH_PAGE_LIMIT = 100
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
BINARY_SIGNATURES = (b"%PDF-", b"PK\x03\x04", b"\x89PNG", b"\xff\xd8\xff", b"GIF8")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_FILENAME_SAFE = re.compile(r"[^A-Za-z0-9._-]")


class ImportFileError(ValueError):
    """整批失败：编码、列、大小、行数等问题，一行都不写入。"""


class RowError(ValueError):
    """单行校验失败，携带不含原始输入的错误信息列表。"""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = errors


def sanitize_echo(value: str | None) -> str | None:
    """报告回显用：截断、替换控制字符，公式前缀加单引号使其失效。"""
    if value is None:
        return None
    text = _CONTROL.sub("?", value)[:MAX_ECHO_LENGTH]
    if text.startswith(FORMULA_PREFIXES):
        text = "'" + text
    return text


def sanitize_filename(name: str | None) -> str:
    """只用于展示与批次记录，绝不用于磁盘路径。"""
    base = (name or "upload.csv").replace("\\", "/").split("/")[-1]
    base = _FILENAME_SAFE.sub("_", base).strip(".") or "upload.csv"
    return base[:255]


def decode_csv_bytes(content: bytes) -> str:
    if not content:
        raise ImportFileError("file is empty")
    if len(content) > MAX_FILE_BYTES:
        raise ImportFileError("file size exceeds limit")
    if b"\x00" in content or content.startswith(BINARY_SIGNATURES):
        raise ImportFileError("file content is not a text CSV")
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ImportFileError("CSV must be UTF-8 encoded") from e


def parse_csv(text: str) -> tuple[list[str], list[tuple[int, list[str]]]]:
    """返回 (表头, [(行号, 单元格)])；表头为第 1 行，空行忽略。"""
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    rows: list[tuple[int, list[str]]] = []
    header: list[str] | None = None
    try:
        for number, cells in enumerate(reader, start=1):
            if header is None:
                header = [c.strip().lower() for c in cells]
                if len(header) > MAX_COLUMNS:
                    raise ImportFileError("too many columns")
                continue
            if not any(c.strip() for c in cells):
                continue
            rows.append((number, cells))
            if len(rows) > MAX_ROWS:
                raise ImportFileError("too many rows")
    except csv.Error as e:
        raise ImportFileError("malformed CSV") from e
    if header is None:
        raise ImportFileError("header row is missing")
    if len(set(header)) != len(header):
        raise ImportFileError("duplicate columns")
    unknown = [h for h in header if h not in TEMPLATE_COLUMNS]
    if unknown:
        raise ImportFileError("unknown columns present")
    missing = [c for c in REQUIRED_COLUMNS if c not in header]
    if missing:
        raise ImportFileError(f"missing required columns: {', '.join(missing)}")
    if not rows:
        raise ImportFileError("no data rows")
    return header, rows


def _decimal(raw: str, name: str) -> Decimal:
    try:
        value = Decimal(raw)
    except InvalidOperation as e:
        raise RowError([f"{name}: invalid number"]) from e
    if not value.is_finite():
        raise RowError([f"{name}: invalid number"])
    return value


def _datetime(raw: str, name: str) -> datetime:
    try:
        return datetime.fromisoformat(raw)
    except ValueError as e:
        raise RowError([f"{name}: invalid ISO 8601 datetime"]) from e


def build_snapshot_write(
    header: list[str], cells: list[str]
) -> tuple[str, SnapshotWrite]:
    """把一行转成 (external_id, SnapshotWrite)；失败抛 RowError，不回显原始值。"""
    if len(cells) != len(header):
        raise RowError(["column count does not match header"])
    row = {h: c.strip() for h, c in zip(header, cells, strict=True)}
    raw_row = dict(zip(header, cells, strict=True))
    errors: list[str] = []

    # 公式前缀必须用未 strip 的原始值检查，否则开头的制表符/回车会被 strip 掉而绕过
    for name in ("external_id", "source_ref"):
        if raw_row.get(name, "").startswith(FORMULA_PREFIXES) or row.get(
            name, ""
        ).startswith(FORMULA_PREFIXES):
            errors.append(f"{name}: must not start with a formula character")
    external_id = row.get("external_id", "")
    if not external_id or len(external_id) > 128 or _CONTROL.search(external_id):
        errors.append("external_id: required, max 128 chars, no control characters")
    if errors:
        raise RowError(errors)

    kwargs: dict = {"source_type": SourceType.import_}
    try:
        kwargs["observed_at"] = _datetime(row["observed_at"], "observed_at")
        kwargs["currency"] = row["currency"]
        for name in ("price", "list_price", "rating"):
            if row.get(name):
                kwargs[name] = _decimal(row[name], name)
        if row.get("review_count"):
            kwargs["review_count"] = int(row["review_count"])
        if row.get("status"):
            kwargs["status"] = SnapshotStatus(row["status"].lower())
        if row.get("source_updated_at"):
            kwargs["source_updated_at"] = _datetime(
                row["source_updated_at"], "source_updated_at"
            )
        kwargs["source_ref"] = row.get("source_ref") or DEFAULT_SOURCE_REF
    except ValueError as e:
        if isinstance(e, RowError):
            raise
        raise RowError(["invalid value in status or review_count"]) from e

    try:
        return external_id, SnapshotWrite(**kwargs)
    except ValidationError as e:
        msgs = [
            f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}"
            for err in e.errors()
        ]
        raise RowError(msgs) from e


def _row(
    number: int,
    external_id: str | None,
    outcome: str,
    errors: list[str] | None = None,
    differs: bool = False,
) -> ImportRowResult:
    return ImportRowResult(
        row_number=number,
        external_id=sanitize_echo(external_id),
        outcome=outcome,
        differs=differs,
        errors=errors or [],
    )


def _batch_status(inserted: int, skipped: int, rejected: int) -> str:
    if rejected == 0:
        return "succeeded"
    return "partial" if inserted + skipped > 0 else "failed"


def run_import(
    *,
    session: Session,
    owner_id: uuid.UUID,
    competitor_id: uuid.UUID,
    filename: str | None,
    content: bytes,
    dry_run: bool,
) -> CompetitorImportReport:
    """预览（dry_run=True，不写库）或导入。

    整批失败（编码/列/大小/行数）抛 ImportFileError，一行都不写；
    行级失败只拒绝该行，有效行照常写入（部分成功）。
    跨租户竞品抛 CompetitorNotFoundError；快照一律经 record_snapshot 写入。
    """
    competitor = get_competitor(
        session=session, owner_id=owner_id, competitor_id=competitor_id
    )
    if competitor.status == CompetitorStatus.archived:
        raise ArchivedTargetError("competitor is archived")
    header, rows = parse_csv(decode_csv_bytes(content))

    parsed: list[tuple[int, str | None, SnapshotWrite | None, list[str]]] = []
    for number, cells in rows:
        try:
            external_id, data = build_snapshot_write(header, cells)
            parsed.append((number, external_id, data, []))
        except RowError as e:
            raw = (
                cells[header.index("external_id")].strip()
                if len(cells) == len(header)
                else None
            )
            parsed.append((number, raw, None, e.errors))

    wanted = {ext for _, ext, data, _ in parsed if data is not None and ext}
    products: dict[str, CompetitorProduct] = {}
    if wanted:
        found = session.exec(
            select(CompetitorProduct).where(
                CompetitorProduct.owner_id == owner_id,
                CompetitorProduct.competitor_id == competitor.id,
                CompetitorProduct.external_id.in_(wanted),  # type: ignore[attr-defined]
            )
        ).all()
        products = {p.external_id: p for p in found}

    now = datetime.now(UTC)
    seen: set[tuple] = set()
    results: list[ImportRowResult] = []
    inserted = skipped = rejected = valid = 0
    for number, external_id, data, errors in parsed:
        if data is None:
            rejected += 1
            results.append(_row(number, external_id, ROW_REJECTED, errors))
            continue
        product = products.get(external_id or "")
        problem: str | None = None
        if product is None:
            problem = "external_id: competitor product not found"
        elif product.status == CompetitorStatus.archived:
            problem = "competitor product is archived"
        elif data.observed_at > now + FUTURE_TOLERANCE:
            problem = "observed_at: is in the future"
        elif (external_id, data.observed_at, data.source_ref) in seen:
            problem = "duplicate row in file"
        if problem is not None or product is None:
            rejected += 1
            results.append(_row(number, external_id, ROW_REJECTED, [problem or ""]))
            continue
        seen.add((external_id, data.observed_at, data.source_ref))
        if dry_run:
            valid += 1
            results.append(_row(number, external_id, ROW_VALID))
            continue
        try:
            result = record_snapshot(
                session=session,
                owner_id=owner_id,
                competitor_product_id=product.id,
                data=data,
            )
        except (ArchivedTargetError, FutureObservationError) as e:
            rejected += 1
            results.append(_row(number, external_id, ROW_REJECTED, [str(e)]))
            continue
        if result.outcome == "inserted":
            inserted += 1
            results.append(_row(number, external_id, ROW_INSERTED))
        else:
            skipped += 1
            results.append(
                _row(number, external_id, ROW_SKIPPED, differs=result.differs)
            )

    report = CompetitorImportReport(
        dry_run=dry_run,
        status="preview",
        total_rows=len(parsed),
        valid_rows=valid,
        rejected_rows=rejected,
        inserted=inserted,
        skipped=skipped,
        rows=results,
    )
    if dry_run:
        return report

    batch = CompetitorImportBatch(
        owner_id=owner_id,
        competitor_id=competitor.id,
        filename=sanitize_filename(filename),
        file_sha256=hashlib.sha256(content).hexdigest(),
        status=_batch_status(inserted, skipped, rejected),
        total_rows=len(parsed),
        inserted=inserted,
        skipped=skipped,
        rejected=rejected,
        source_type=SourceType.import_,
    )
    session.add(batch)
    session.commit()
    session.refresh(batch)
    report.batch_id = batch.id
    report.status = batch.status
    return report


def list_import_batches(
    *,
    session: Session,
    owner_id: uuid.UUID,
    competitor_id: uuid.UUID | None = None,
    skip: int = 0,
    limit: int = 20,
    view_all: bool = False,
) -> tuple[list[CompetitorImportBatch], int]:
    """只返回当前 owner 的批次元数据（不含文件内容与逐行明细）。"""
    conds = [] if view_all else [CompetitorImportBatch.owner_id == owner_id]
    if competitor_id is not None:
        conds.append(CompetitorImportBatch.competitor_id == competitor_id)
    total = session.exec(
        select(func.count()).select_from(CompetitorImportBatch).where(*conds)
    ).one()
    rows = session.exec(
        select(CompetitorImportBatch)
        .where(*conds)
        .order_by(
            CompetitorImportBatch.created_at.desc(),  # type: ignore[attr-defined]
            CompetitorImportBatch.id,
        )
        .offset(skip)
        .limit(min(limit, MAX_BATCH_PAGE_LIMIT))
    ).all()
    return list(rows), total


def get_template_csv() -> str:
    """模板仅含表头与一行说明性示例，不含公式字符开头的单元格。"""
    example = [
        "SKU-001",
        "2026-12-01T08:00:00+08:00",
        "CNY",
        "99.50",
        "120.00",
        "ok",
        "4.5",
        "128",
        "csv",
        "2026-12-01T07:30:00+08:00",
    ]
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(TEMPLATE_COLUMNS)
    writer.writerow(example)
    return out.getvalue()
