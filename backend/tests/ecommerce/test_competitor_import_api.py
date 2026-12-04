"""EC-023 竞品 CSV 导入 API 测试：上传边界、跨租户 404、归档 409、预览不写库、批次隔离。"""

import uuid

from fastapi.testclient import TestClient
from sqlmodel import Session, func, select

from app.domains.competitors.import_schemas import MAX_FILE_BYTES
from app.models_ecommerce import CompetitorSnapshot
from tests.ecommerce.test_competitors_api import (
    API,
    new_competitor,
    new_cp,
    tenant,
)

BASE = f"{API}/competitor-imports"
HEADER = "external_id,observed_at,currency,price,list_price,source_ref\n"
T1 = "2026-11-01T08:00:00+08:00"


def csv_bytes(*rows: str) -> bytes:
    return (HEADER + "\n".join(rows) + "\n").encode()


def upload(
    client: TestClient,
    headers: dict,
    path: str,
    competitor_id: str,
    content: bytes,
    filename: str = "a.csv",
    mime: str = "text/csv",
):
    return client.post(
        f"{BASE}{path}",
        data={"competitor_id": competitor_id},
        files={"file": (filename, content, mime)},
        headers=headers,
    )


def snapshot_count(db: Session, owner_id: uuid.UUID) -> int:
    return db.exec(
        select(func.count())
        .select_from(CompetitorSnapshot)
        .where(CompetitorSnapshot.owner_id == owner_id)
    ).one()


def test_template_download_requires_auth_and_is_csv(
    client: TestClient, db: Session
) -> None:
    with tenant(client, db, "tpl") as (_, h):
        r = client.get(f"{BASE}/template", headers=h)
        assert r.status_code == 200, r.text
        assert r.headers["content-type"].startswith("text/csv")
        assert "external_id" in r.text.split("\n")[0]
        client.cookies.clear()
        assert client.get(f"{BASE}/template").status_code in (401, 403)


def test_preview_then_import_flow(client: TestClient, db: Session) -> None:
    with tenant(client, db, "flow") as (user, h):
        comp = new_competitor(client, h)
        new_cp(client, h, comp["id"], ext="A1")
        content = csv_bytes(f"A1,{T1},CNY,10.00,12.00,r1", f"A1,{T1},CNY,abc,,r2")
        p = upload(client, h, "/preview", comp["id"], content)
        assert p.status_code == 200, p.text
        body = p.json()
        assert body["dry_run"] and body["valid_rows"] == 1 and body["rejected_rows"] == 1
        assert body["batch_id"] is None
        assert snapshot_count(db, user.id) == 0

        r = upload(client, h, "", comp["id"], content)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] == "partial" and body["inserted"] == 1
        assert [x["row_number"] for x in body["rows"]] == [2, 3]
        assert body["rows"][1]["outcome"] == "rejected" and body["rows"][1]["errors"]
        assert snapshot_count(db, user.id) == 1

        again = upload(client, h, "", comp["id"], content).json()
        assert again["inserted"] == 0 and again["skipped"] == 1
        assert snapshot_count(db, user.id) == 1

        batches = client.get(BASE, headers=h).json()
        assert batches["count"] == 2
        assert all("owner_id" not in b for b in batches["data"])


def test_upload_boundaries(client: TestClient, db: Session) -> None:
    with tenant(client, db, "bound") as (user, h):
        comp = new_competitor(client, h)
        new_cp(client, h, comp["id"], ext="B1")
        good = csv_bytes(f"B1,{T1},CNY,10,,r")
        cid = comp["id"]
        assert upload(client, h, "", cid, good, filename="a.txt").status_code == 400
        assert upload(client, h, "", cid, good, filename="a.csv.exe").status_code == 400
        assert upload(client, h, "", cid, good, mime="image/png").status_code == 415
        big = b"a" * (MAX_FILE_BYTES + 1)
        assert upload(client, h, "", cid, big).status_code == 413
        assert upload(client, h, "", cid, b"").status_code == 400
        assert upload(client, h, "", cid, b"%PDF-1.4 x").status_code == 400
        assert upload(client, h, "", cid, b"a,b\x00\n1,2\n").status_code == 400
        assert upload(client, h, "", cid, "external_id\n商品".encode("gbk")).status_code == 400
        assert upload(client, h, "", cid, b"external_id,observed_at\nA,x\n").status_code == 400
        assert snapshot_count(db, user.id) == 0
        assert client.get(BASE, headers=h).json()["count"] == 0


def test_missing_file_or_competitor_id_is_422(client: TestClient, db: Session) -> None:
    with tenant(client, db, "miss") as (_, h):
        comp = new_competitor(client, h)
        r = client.post(f"{BASE}/preview", data={"competitor_id": comp["id"]}, headers=h)
        assert r.status_code == 422
        r = client.post(
            f"{BASE}/preview",
            files={"file": ("a.csv", b"x", "text/csv")},
            headers=h,
        )
        assert r.status_code == 422


def test_cross_tenant_and_unknown_competitor_404(client: TestClient, db: Session) -> None:
    with tenant(client, db, "xa") as (a, ha), tenant(client, db, "xb") as (_, hb):
        comp = new_competitor(client, ha)
        new_cp(client, ha, comp["id"], ext="C1")
        content = csv_bytes(f"C1,{T1},CNY,10,,r")
        for path in ("/preview", ""):
            assert upload(client, hb, path, comp["id"], content).status_code == 404
            assert upload(client, hb, path, str(uuid.uuid4()), content).status_code == 404
        assert snapshot_count(db, a.id) == 0
        client.cookies.clear()
        assert upload(client, {}, "", comp["id"], content).status_code in (401, 403)


def test_archived_competitor_409(client: TestClient, db: Session) -> None:
    with tenant(client, db, "arch") as (user, h):
        comp = new_competitor(client, h)
        new_cp(client, h, comp["id"], ext="D1")
        client.delete(f"{API}/competitors/{comp['id']}", headers=h)
        r = upload(client, h, "", comp["id"], csv_bytes(f"D1,{T1},CNY,10,,r"))
        assert r.status_code == 409
        assert snapshot_count(db, user.id) == 0


def test_formula_cells_rejected_over_http(client: TestClient, db: Session) -> None:
    with tenant(client, db, "form") as (user, h):
        comp = new_competitor(client, h)
        new_cp(client, h, comp["id"], ext="E1")
        content = csv_bytes('"=HYPERLINK(1)",' + f"{T1},CNY,10,,r")
        body = upload(client, h, "", comp["id"], content).json()
        assert body["rejected_rows"] == 1 and body["inserted"] == 0
        assert not (body["rows"][0]["external_id"] or "").startswith("=")
        assert snapshot_count(db, user.id) == 0


def test_batches_are_owner_isolated_and_paginated(client: TestClient, db: Session) -> None:
    with tenant(client, db, "ba") as (_, ha), tenant(client, db, "bb") as (_, hb):
        comp = new_competitor(client, ha)
        new_cp(client, ha, comp["id"], ext="F1")
        upload(client, ha, "", comp["id"], csv_bytes(f"F1,{T1},CNY,10,,r"))
        assert client.get(BASE, headers=ha).json()["count"] == 1
        assert client.get(BASE, headers=hb).json() == {"data": [], "count": 0}
        assert client.get(BASE, params={"limit": 101}, headers=ha).status_code == 422
        assert client.get(BASE, params={"skip": -1}, headers=ha).status_code == 422
        filtered = client.get(BASE, params={"competitor_id": comp["id"]}, headers=ha)
        assert filtered.json()["count"] == 1
