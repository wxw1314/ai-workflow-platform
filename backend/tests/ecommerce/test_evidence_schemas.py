import json
from decimal import Decimal
from uuid import UUID

import pytest
from pydantic import ValidationError

from app.domains.analysis.evidence_schemas import (
    EvidenceBundle,
    EvidenceItem,
    RagEvidenceSource,
)

SUBJECT_ID = "05fc74cc-410b-4d65-80d8-5fcbdf1498aa"
SNAPSHOT_ID = "9654a83a-2135-48ac-aa35-e31f85e405e8"
PERIOD = {"start": "2026-12-04T09:00:00Z", "end": "2026-12-04T09:00:00Z"}


def price_item(**changes: object) -> dict:
    return {
        "id": "price-1",
        "metric": "competitor_price",
        "subject_id": SUBJECT_ID,
        "definition": "observed selling price",
        "value": "19.90",
        "unit": "money",
        "currency": "CNY",
        "period": PERIOD,
        "source": {"kind": "competitor_snapshot", "snapshot_id": SNAPSHOT_ID},
        "collected_at": "2026-12-04T09:02:00Z",
        "status": "available",
        **changes,
    }


def claim(kind: str = "fact", *ids: str) -> dict:
    return {
        "id": "claim-1",
        "kind": kind,
        "text": "Observed prices",
        "evidence_ids": ids,
    }


def test_decimal_round_trip_and_unknown_coverage() -> None:
    bundle = EvidenceBundle(items=[price_item()], claims=[claim("fact", "price-1")])

    encoded = bundle.model_dump_json()
    assert json.loads(encoded)["items"][0]["value"] == "19.90"
    decoded = EvidenceBundle.model_validate_json(encoded)
    assert decoded == bundle
    assert decoded.items[0].value == Decimal("19.90")
    assert decoded.items[0].coverage is None


@pytest.mark.parametrize(
    "changes",
    [
        {"source": None},
        {"source": {"kind": "competitor_snapshot"}},
        {"status": "unavailable", "limitations": ["source failed"], "value": "0"},
        {"status": "unavailable", "value": None},
        {"currency": None},
        {"unit": "items"},
        {"value": "NaN"},
        {"value": True},
        {"coverage": "1.01"},
        {"coverage": "0.5"},
        {"period": {"start": "2026-12-05T00:00:00Z", "end": PERIOD["end"]}},
        {"collected_at": "2026-12-04T09:02:00"},
        {"collected_at": None},
        {"unit": " "},
        {"owner_id": SUBJECT_ID},
    ],
)
def test_rejects_invalid_metric(changes: dict) -> None:
    with pytest.raises(ValidationError):
        EvidenceItem.model_validate(price_item(**changes))


def test_missing_source_is_explicit_and_cannot_support_fact() -> None:
    missing = price_item(
        status="unavailable",
        value=None,
        source=None,
        collected_at=None,
        limitations=["没有可访问的价格快照"],
    )
    bundle = EvidenceBundle(items=[missing], limitations=["竞品价格证据不足"])
    assert bundle.items[0].source is None
    assert bundle.items[0].value is None
    with pytest.raises(ValidationError):
        EvidenceBundle(items=[missing], claims=[claim("fact", "price-1")])


@pytest.mark.parametrize("status", ["stale", "conflict"])
def test_stale_or_conflicted_values_remain_traceable(status: str) -> None:
    item = price_item(status=status, limitations=["价格无法用于当前分析"])
    assert EvidenceBundle(items=[item]).items[0].value == Decimal("19.90")
    with pytest.raises(ValidationError):
        EvidenceBundle(items=[item], claims=[claim("inference", "price-1")])


def test_partial_evidence_retains_limitations() -> None:
    with pytest.raises(ValidationError):
        EvidenceItem.model_validate(price_item(status="partial", coverage="0.8"))
    item = price_item(status="partial", coverage="0.8", limitations=["覆盖率为 80%"])
    assert EvidenceBundle(items=[item], claims=[claim("fact", "price-1")]).items[
        0
    ].coverage == Decimal("0.8")


@pytest.mark.parametrize("kind", ["fact", "inference", "assumption"])
def test_rejects_dangling_references(kind: str) -> None:
    with pytest.raises(ValidationError):
        EvidenceBundle(items=[price_item()], claims=[claim(kind, "unknown")])


def test_only_assumption_can_omit_references() -> None:
    for kind in ("fact", "inference"):
        with pytest.raises(ValidationError):
            EvidenceBundle(claims=[claim(kind)])
    assert EvidenceBundle(claims=[claim("assumption")]).claims[0].evidence_ids == ()


def test_rejects_duplicate_ids_and_references() -> None:
    item = price_item()
    with pytest.raises(ValidationError):
        EvidenceBundle(items=[item, item])
    with pytest.raises(ValidationError):
        EvidenceBundle(items=[item], claims=[claim("fact", "price-1", "price-1")])
    with pytest.raises(ValidationError):
        EvidenceBundle(items=[item], claims=[claim("fact", "price-1")] * 2)


@pytest.mark.parametrize(
    "changes",
    [
        {"currency": "USD"},
        {"unit": "items", "currency": None},
        {"definition": "list price"},
        {"value": "18.00"},
    ],
)
def test_rejects_incompatible_sources_for_same_metric(changes: dict) -> None:
    other = price_item(
        id="price-2",
        source={
            "kind": "competitor_snapshot",
            "snapshot_id": "20b306ff-db91-4b9d-aac5-529f7ab3cb07",
        },
        **changes,
    )
    items = [price_item(), other]
    assert len(EvidenceBundle(items=items).items) == 2
    with pytest.raises(ValidationError):
        EvidenceBundle(items=items, claims=[claim("fact", "price-1", "price-2")])
    with pytest.raises(ValidationError):
        EvidenceBundle(items=items, claims=[claim("fact", "price-1")])


def test_same_metric_can_compare_distinct_periods() -> None:
    other = price_item(
        id="price-2",
        value="20.00",
        period={"start": "2026-12-03T09:00:00Z", "end": "2026-12-03T09:00:00Z"},
        source={
            "kind": "competitor_snapshot",
            "snapshot_id": "20b306ff-db91-4b9d-aac5-529f7ab3cb07",
        },
    )
    assert (
        len(
            EvidenceBundle(
                items=[price_item(), other],
                claims=[claim("fact", "price-1", "price-2")],
            ).claims
        )
        == 1
    )


def test_claim_cannot_compare_currencies_across_periods() -> None:
    other = price_item(
        id="price-2",
        currency="USD",
        period={"start": "2026-12-03T09:00:00Z", "end": "2026-12-03T09:00:00Z"},
    )
    with pytest.raises(
        ValidationError, match="incompatible definitions, units or currencies"
    ):
        EvidenceBundle(
            items=[price_item(), other],
            claims=[claim("inference", "price-1", "price-2")],
        )


def test_reported_conflict_cannot_be_bypassed_with_another_source() -> None:
    other = price_item(
        id="price-2",
        status="conflict",
        limitations=["来源已标记冲突"],
    )
    with pytest.raises(ValidationError, match="conflicting observations"):
        EvidenceBundle(items=[price_item(), other], claims=[claim("fact", "price-1")])


def test_observed_zero_sales_keeps_currency_and_scope() -> None:
    item = price_item(
        metric="net_sales",
        source={"kind": "sales_orders"},
        collected_at=None,
        definition="Net sales after refunds",
        period={"start": "2026-12-03T16:00:00Z", "end": "2026-12-04T16:00:00Z"},
        value="0.00",
    )
    assert EvidenceItem.model_validate(item).value == Decimal("0.00")


def test_rag_source_reuses_existing_chunk_identity() -> None:
    chunk = {
        "document_id": SUBJECT_ID,
        "chunk_id": SNAPSHOT_ID,
        "content": "正文保留在现有 RAG 响应内",
        "character_count": 16,
        "score": 0.9,
    }
    source = RagEvidenceSource.from_chunk(chunk)
    bundle = EvidenceBundle(
        items=[{"id": "policy", "source": source, "status": "available"}],
        claims=[claim("fact", "policy")],
    )
    assert source.document_id == UUID(SUBJECT_ID)
    assert source.chunk_id == UUID(SNAPSHOT_ID)
    assert "正文" not in bundle.model_dump_json()
