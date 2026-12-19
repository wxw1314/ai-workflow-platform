"""EC-023 竞品 CSV 导入 Service 测试：恶意 CSV、公式注入、整批失败、部分成功、幂等、跨租户。"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, func, select

from app.domains.competitors.import_schemas import (
    MAX_COLUMNS,
    MAX_FILE_BYTES,
    MAX_ROWS,
    TEMPLATE_COLUMNS,
)
from app.domains.competitors.import_service import (
    ImportFileError,
    decode_csv_bytes,
    get_template_csv,
    list_import_batches,
    parse_csv,
    run_import,
    sanitize_echo,
    sanitize_filename,
)
from app.domains.competitors.service import (
    ArchivedTargetError,
    CompetitorNotFoundError,
)
from app.models_ecommerce import CompetitorSnapshot
from tests.ecommerce.test_competitors_api import (
    API,
    new_competitor,
    new_cp,
    tenant,
)

HEADER = "external_id,observed_at,currency,price,list_price,source_ref\n"
T1 = "2026-11-01T08:00:00+08:00"
T2 = "2026-11-02T08:00:00+08:00"


def csv_bytes(*rows: str, header: str = HEADER) -> bytes:
    return (header + "\n".join(rows) + "\n").encode("utf-8")


def snapshot_count(db: Session, owner_id: uuid.UUID) -> int:
    return db.exec(
        select(func.count())
        .select_from(CompetitorSnapshot)
        .where(CompetitorSnapshot.owner_id == owner_id)
    ).one()


def run(db, owner, competitor_id, content, dry_run=False, filename="a.csv"):
    return run_import(
        session=db,
        owner_id=owner.id,
        competitor_id=uuid.UUID(competitor_id),
        filename=filename,
        content=content,
        dry_run=dry_run,
    )


# ---------- 纯函数：整批失败 ----------


def test_decode_rejects_empty_oversize_binary_and_bad_encoding() -> None:
    with pytest.raises(ImportFileError):
        decode_csv_bytes(b"")
    with pytest.raises(ImportFileError):
        decode_csv_bytes(b"a" * (MAX_FILE_BYTES + 1))
    with pytest.raises(ImportFileError):
        decode_csv_bytes(b"external_id\x00,x\n")
    with pytest.raises(ImportFileError):
        decode_csv_bytes(b"%PDF-1.4 fake")
    with pytest.raises(ImportFileError):
        decode_csv_bytes(b"PK\x03\x04zipdata")
    with pytest.raises(ImportFileError):
        decode_csv_bytes("external_id\n商品".encode("gbk"))


def test_decode_accepts_utf8_and_bom() -> None:
    assert decode_csv_bytes("external_id\n商品".encode()).endswith("商品")
    assert decode_csv_bytes(b"\xef\xbb\xbfexternal_id\n").startswith("external_id")


def test_parse_rejects_bad_structure() -> None:
    with pytest.raises(ImportFileError, match="missing required"):
        parse_csv("external_id,observed_at\nA,2026-11-01T00:00:00+00:00\n")
    with pytest.raises(ImportFileError, match="unknown columns"):
        parse_csv(HEADER.strip() + ",evil\nA,t,CNY,1,2,r,x\n")
    with pytest.raises(ImportFileError, match="duplicate"):
        parse_csv("external_id,external_id,observed_at,currency\nA,A,t,CNY\n")
    with pytest.raises(ImportFileError, match="no data rows"):
        parse_csv(HEADER)
    with pytest.raises(ImportFileError):
        parse_csv("")


def test_parse_rejects_too_many_columns_and_rows() -> None:
    wide = ",".join(f"c{i}" for i in range(MAX_COLUMNS + 1)) + "\n1\n"
    with pytest.raises(ImportFileError, match="too many columns"):
        parse_csv(wide)
    many = HEADER + "A,t,CNY,1,2,r\n" * (MAX_ROWS + 1)
    with pytest.raises(ImportFileError, match="too many rows"):
        parse_csv(many)


def test_sanitize_echo_and_filename() -> None:
    assert sanitize_echo("=cmd|' /C calc'!A0").startswith("'=")
    assert len(sanitize_echo("x" * 500)) == 64
    assert "\n" not in sanitize_echo("a\nb")
    assert sanitize_echo(None) is None
    assert "/" not in sanitize_filename("../../etc/passwd.csv")
    assert sanitize_filename("..\\..\\x.csv") == "x.csv"
    assert sanitize_filename(None) == "upload.csv"
    assert len(sanitize_filename("a" * 400 + ".csv")) <= 255


def test_template_has_all_columns_and_no_formula_cells() -> None:
    text = get_template_csv()
    lines = text.strip().split("\n")
    assert lines[0].split(",") == list(TEMPLATE_COLUMNS)
    parse_csv(text)
    for cell in lines[1].split(","):
        assert not cell.startswith(("=", "+", "-", "@"))


# ---------- 编排：预览、导入、幂等 ----------


def test_preview_does_not_write(client: TestClient, db: Session) -> None:
    with tenant(client, db, "prev") as (user, h):
        comp = new_competitor(client, h)
        new_cp(client, h, comp["id"], ext="P1")
        report = run(db, user, comp["id"], csv_bytes(f"P1,{T1},CNY,10.00,12.00,r1"), dry_run=True)
        assert report.dry_run and report.status == "preview"
        assert report.valid_rows == 1 and report.inserted == 0
        assert report.batch_id is None
        assert snapshot_count(db, user.id) == 0
        assert list_import_batches(session=db, owner_id=user.id)[1] == 0


def test_import_writes_snapshots_and_batch(client: TestClient, db: Session) -> None:
    with tenant(client, db, "imp") as (user, h):
        comp = new_competitor(client, h)
        new_cp(client, h, comp["id"], ext="I1")
        content = csv_bytes(f"I1,{T1},CNY,10.00,12.00,r1", f"I1,{T2},CNY,11.00,,r2")
        report = run(db, user, comp["id"], content, filename="../../evil.csv")
        assert report.status == "succeeded" and report.inserted == 2
        assert report.batch_id is not None
        assert snapshot_count(db, user.id) == 2
        batches, total = list_import_batches(session=db, owner_id=user.id)
        assert total == 1 and batches[0].filename == "evil.csv"
        assert len(batches[0].file_sha256) == 64
        snap = db.exec(
            select(CompetitorSnapshot).where(CompetitorSnapshot.owner_id == user.id)
        ).first()
        assert snap is not None and snap.source_type == "import"


def test_reimport_same_file_is_idempotent(client: TestClient, db: Session) -> None:
    with tenant(client, db, "idem") as (user, h):
        comp = new_competitor(client, h)
        new_cp(client, h, comp["id"], ext="D1")
        content = csv_bytes(f"D1,{T1},CNY,10.00,12.00,r1")
        first = run(db, user, comp["id"], content)
        second = run(db, user, comp["id"], content)
        assert first.inserted == 1 and second.inserted == 0 and second.skipped == 1
        assert second.rows[0].outcome == "skipped" and not second.rows[0].differs
        assert snapshot_count(db, user.id) == 1


def test_reimport_with_different_price_flags_differs_not_overwrite(
    client: TestClient, db: Session
) -> None:
    with tenant(client, db, "diff") as (user, h):
        comp = new_competitor(client, h)
        new_cp(client, h, comp["id"], ext="F1")
        run(db, user, comp["id"], csv_bytes(f"F1,{T1},CNY,10.00,12.00,r1"))
        second = run(db, user, comp["id"], csv_bytes(f"F1,{T1},CNY,99.00,120.00,r1"))
        assert second.skipped == 1 and second.rows[0].differs
        snap = db.exec(
            select(CompetitorSnapshot).where(CompetitorSnapshot.owner_id == user.id)
        ).one()
        assert str(snap.price) == "10.00"


# ---------- 部分成功与错误行 ----------


def test_partial_success_bad_rows_not_written(client: TestClient, db: Session) -> None:
    future = (datetime.now(UTC) + timedelta(days=3)).isoformat()
    with tenant(client, db, "part") as (user, h):
        comp = new_competitor(client, h)
        new_cp(client, h, comp["id"], ext="G1")
        content = csv_bytes(
            f"G1,{T1},CNY,10.00,12.00,r1",  # 行 2 有效
            f"G1,{T2},CNY,abc,12.00,r2",  # 行 3 非法金额
            f"G1,{T2},CNY,-5,,r3",  # 行 4 负价
            f"G1,{T2},,10,,r4",  # 行 5 币种缺失
            "G1,2026-11-03T08:00:00,CNY,10,,r5",  # 行 6 无时区
            f"G1,{future},CNY,10,,r6",  # 行 7 未来时间
            f"NOPE,{T2},CNY,10,,r7",  # 行 8 竞品商品不存在
            f"G1,{T2},CNY,10,12,r8,extra",  # 行 9 列数不符
            f"G1,{T2},CNY,20,10,r9",  # 行 10 划线价低于价格
        )
        report = run(db, user, comp["id"], content)
        assert report.status == "partial"
        assert report.inserted == 1 and report.rejected_rows == 8
        assert report.total_rows == 9
        by_row = {r.row_number: r for r in report.rows}
        assert by_row[2].outcome == "inserted"
        for n in range(3, 11):
            assert by_row[n].outcome == "rejected" and by_row[n].errors, n
        assert snapshot_count(db, user.id) == 1
        batch = list_import_batches(session=db, owner_id=user.id)[0][0]
        assert batch.status == "partial" and batch.rejected == 8


def test_all_rows_rejected_is_failed_and_writes_no_snapshot(
    client: TestClient, db: Session
) -> None:
    with tenant(client, db, "fail") as (user, h):
        comp = new_competitor(client, h)
        new_cp(client, h, comp["id"], ext="H1")
        report = run(db, user, comp["id"], csv_bytes(f"H1,{T1},CNY,abc,,r1"))
        assert report.status == "failed" and report.inserted == 0
        assert snapshot_count(db, user.id) == 0


def test_duplicate_row_in_file_rejected(client: TestClient, db: Session) -> None:
    with tenant(client, db, "dup") as (user, h):
        comp = new_competitor(client, h)
        new_cp(client, h, comp["id"], ext="K1")
        row = f"K1,{T1},CNY,10.00,12.00,r1"
        report = run(db, user, comp["id"], csv_bytes(row, row))
        assert report.inserted == 1 and report.rejected_rows == 1
        assert "duplicate" in report.rows[1].errors[0]


def test_whole_file_failure_writes_nothing(client: TestClient, db: Session) -> None:
    with tenant(client, db, "whole") as (user, h):
        comp = new_competitor(client, h)
        new_cp(client, h, comp["id"], ext="L1")
        with pytest.raises(ImportFileError):
            run(db, user, comp["id"], b"external_id,observed_at\nL1,x\n")
        assert snapshot_count(db, user.id) == 0
        assert list_import_batches(session=db, owner_id=user.id)[1] == 0


# ---------- 公式注入 ----------


@pytest.mark.parametrize("payload", ["=1+1", "+SUM(A1)", "-2+3", "@cmd", "\tx", "\rx"])
def test_formula_cells_rejected_and_echo_escaped(
    client: TestClient, db: Session, payload: str
) -> None:
    with tenant(client, db, "form") as (user, h):
        comp = new_competitor(client, h)
        new_cp(client, h, comp["id"], ext="M1")
        quoted = '"' + payload + '"'
        content = csv_bytes(
            f"{quoted},{T1},CNY,10,,r1",  # external_id 公式
            f"M1,{T2},CNY,10,,{quoted}",  # source_ref 公式
        )
        report = run(db, user, comp["id"], content)
        assert report.inserted == 0 and report.rejected_rows == 2
        assert snapshot_count(db, user.id) == 0
        for r in report.rows:
            echoed = r.external_id or ""
            assert not echoed.startswith(("=", "+", "-", "@", "\t", "\r"))


def test_default_source_ref_is_csv(client: TestClient, db: Session) -> None:
    with tenant(client, db, "ref") as (user, h):
        comp = new_competitor(client, h)
        new_cp(client, h, comp["id"], ext="N1")
        run(db, user, comp["id"], csv_bytes(f"N1,{T1},CNY,10,,"))
        snap = db.exec(
            select(CompetitorSnapshot).where(CompetitorSnapshot.owner_id == user.id)
        ).one()
        assert snap.source_ref == "csv"


# ---------- 租户与归档 ----------


def test_cross_tenant_competitor_not_found(client: TestClient, db: Session) -> None:
    with tenant(client, db, "ta") as (a, ha), tenant(client, db, "tb") as (b, _):
        comp = new_competitor(client, ha)
        new_cp(client, ha, comp["id"], ext="Z1")
        with pytest.raises(CompetitorNotFoundError):
            run(db, b, comp["id"], csv_bytes(f"Z1,{T1},CNY,10,,r"))
        assert snapshot_count(db, a.id) == 0


def test_other_tenants_external_id_not_matched(client: TestClient, db: Session) -> None:
    with tenant(client, db, "xa") as (a, ha), tenant(client, db, "xb") as (b, hb):
        comp_a = new_competitor(client, ha)
        new_cp(client, ha, comp_a["id"], ext="SHARED")
        comp_b = new_competitor(client, hb)
        report = run(db, b, comp_b["id"], csv_bytes(f"SHARED,{T1},CNY,10,,r"))
        assert report.inserted == 0 and report.rejected_rows == 1
        assert "not found" in report.rows[0].errors[0]
        assert snapshot_count(db, a.id) == 0 and snapshot_count(db, b.id) == 0


def test_archived_competitor_and_product(client: TestClient, db: Session) -> None:
    with tenant(client, db, "arch") as (user, h):
        comp = new_competitor(client, h)
        cp = new_cp(client, h, comp["id"], ext="R1")
        client.delete(f"{API}/competitor-products/{cp['id']}", headers=h)
        report = run(db, user, comp["id"], csv_bytes(f"R1,{T1},CNY,10,,r"))
        assert report.inserted == 0 and "archived" in report.rows[0].errors[0]
        client.delete(f"{API}/competitors/{comp['id']}", headers=h)
        with pytest.raises(ArchivedTargetError):
            run(db, user, comp["id"], csv_bytes(f"R1,{T1},CNY,10,,r"))


def test_echo_never_contains_other_cell_values(client: TestClient, db: Session) -> None:
    with tenant(client, db, "echo") as (user, h):
        comp = new_competitor(client, h)
        new_cp(client, h, comp["id"], ext="E1")
        report = run(db, user, comp["id"], csv_bytes(f"E1,{T1},CNY,SECRET-PRICE,,r"))
        assert "SECRET-PRICE" not in report.model_dump_json()
