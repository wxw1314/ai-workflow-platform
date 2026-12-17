"""报告管线契约：证据 ID、草稿归一化、证据归属与状态推导。

覆盖 EC-036 报告链路上真实运行时的断裂点：
- 销售聚合脱敏后无法解析成证据（指标永远为空）
- 模型无法获得证据 ID（推断永远被降级为限制）
- 单条指标格式错误导致整份报告丢弃
"""

import json
from decimal import Decimal
from uuid import uuid4

from langchain_core.messages import ToolMessage

from app.domains.analysis.agent_tools import ToolCallGuard, _mask_for_llm
from app.domains.analysis.report_evidence import (
    build_report_evidence,
    derive_status,
    evidence_ids_for_tool,
    finalize_report,
)
from app.domains.analysis.report_parsing import normalize_draft, parse_draft
from app.domains.analysis.report_schemas import ReportDraft, ReportStatus

PRODUCT_ID = "11111111-1111-1111-1111-111111111111"


def _sales_payload(**overrides):
    data = {
        "product_id": PRODUCT_ID,
        "date_from": "2026-12-01",
        "date_to": "2026-12-07",
        "days_in_range": 7,
        "days_with_orders": 2,
        "currency": "CNY",
        "total_revenue": "28.00",
        "total_units_sold": 3,
        "order_count": 2,
    }
    data.update(overrides)
    return {"ok": True, "tool": "query_product_sales", "source": "sales.aggregate", "data": data}


def _sales_message(payload=None) -> ToolMessage:
    return ToolMessage(
        name="query_product_sales",
        tool_call_id=str(uuid4()),
        content=json.dumps(payload or _sales_payload()),
    )


def _price_payload(price: str = "88.00") -> dict:
    snapshot_id = "22222222-2222-2222-2222-222222222222"
    competitor_id = "33333333-3333-3333-3333-333333333333"
    return {
        "ok": True,
        "tool": "query_competitor_snapshots",
        "source": "competitors.snapshots",
        "data": {
            "items": [
                {
                    "id": snapshot_id,
                    "competitor_product_id": competitor_id,
                    "price": price,
                    "list_price": None,
                    "currency": "CNY",
                    "rating": None,
                    "review_count": None,
                    "status": "ok",
                    "observed_at": "2026-12-08T08:00:00Z",
                    "source_updated_at": None,
                    "collected_at": "2026-12-08T08:30:00Z",
                    "source_type": "manual",
                    "source_ref": None,
                    "is_demo": False,
                    "conflict": False,
                }
            ]
        },
    }


def _report_json(**overrides) -> str:
    payload = {
        "conclusion": "近 7 天销量为 3 件。",
        "metrics": [
            {"name": "total_units_sold", "value": "3", "unit": "units"},
        ],
        "sections": [
            {
                "kind": "inference",
                "text": "销量偏低，需要检查流量。",
                "evidence_ids": [f"sales.{PRODUCT_ID}.2026-12-01.2026-12-07.total_units_sold"],
            }
        ],
    }
    payload.update(overrides)
    return json.dumps(payload, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 1. 证据 ID 由业务范围推导，可被模型复制
# ---------------------------------------------------------------------------


class TestEvidenceIds:
    def test_sales_evidence_ids_use_business_scope_not_message_position(self) -> None:
        bundle = build_report_evidence([_sales_message()])
        assert bundle is not None
        assert {item.id for item in bundle.items} == {
            f"sales.{PRODUCT_ID}.2026-12-01.2026-12-07.{metric}"
            for metric in ("total_revenue", "total_units_sold", "order_count")
        }

    def test_evidence_ids_for_tool_matches_bundle_ids(self) -> None:
        payload = _sales_payload()
        injected = evidence_ids_for_tool("query_product_sales", payload)
        bundle = build_report_evidence([_sales_message(payload)])
        assert bundle is not None
        assert sorted(injected) == sorted(item.id for item in bundle.items)

    def test_unknown_tool_has_no_evidence_ids(self) -> None:
        assert evidence_ids_for_tool("calculate_sales_change", {"ok": True, "data": {}}) == []


# ---------------------------------------------------------------------------
# 2. 脱敏边界：聚合值给真值，价格保留指数
# ---------------------------------------------------------------------------


class TestMaskingBoundary:
    def test_aggregate_values_reach_model_unmasked(self) -> None:
        masked = _mask_for_llm(
            {"data": {"total_revenue": "28.00", "total_units_sold": 3, "order_count": 2}}
        )
        assert masked["data"] == {
            "total_revenue": "28.00",
            "total_units_sold": 3,
            "order_count": 2,
        }

    def test_price_is_still_masked_to_index(self) -> None:
        masked = _mask_for_llm({"data": {"price": "88.00"}})
        assert masked["data"]["price"] == "100.00"

    def test_guard_result_exposes_evidence_ids_and_real_aggregates(self) -> None:
        guard = ToolCallGuard()
        text = guard.invoke(
            "query_product_sales", {}, lambda: {"source": "sales.aggregate", "data": _sales_payload()["data"]}
        )
        payload = json.loads(text)
        assert payload["data"]["total_revenue"] == "28.00"
        assert (
            f"sales.{PRODUCT_ID}.2026-12-01.2026-12-07.total_units_sold"
            in payload["evidence_ids"]
        )

    def test_guard_serializes_concurrent_tool_calls(self) -> None:
        """同一轮并行 tool_call 共享一个 Session，guard 必须串行化执行。"""
        import threading
        import time

        guard = ToolCallGuard()
        state = {"active": 0, "peak": 0}
        state_lock = threading.Lock()

        def operation() -> dict:
            with state_lock:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
            time.sleep(0.03)
            with state_lock:
                state["active"] -= 1
            return {"source": "sales.aggregate", "data": _sales_payload()["data"]}

        threads = [
            threading.Thread(
                target=guard.invoke,
                args=("query_product_sales", {"i": index}, operation),
            )
            for index in range(4)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert state["peak"] == 1, "并发工具调用必须串行访问同一个 Session"


# ---------------------------------------------------------------------------
# 3. 草稿归一化：格式错误只丢单条，不丢整份报告
# ---------------------------------------------------------------------------


class TestNormalizeDraft:
    def test_currency_symbol_and_thousands_are_normalized(self) -> None:
        draft, dropped = normalize_draft(
            {
                "conclusion": "ok",
                "metrics": [
                    {"name": "销售额", "value": "¥1,234.50", "unit": "元", "currency": "元"}
                ],
            },
            query="q",
        )
        assert dropped == ()
        metric = draft.metrics[0]
        assert metric.name == "total_revenue"
        assert metric.value == "1234.50"
        assert metric.unit == "money"
        assert metric.currency == "CNY"

    def test_unparseable_value_drops_only_that_metric(self) -> None:
        draft, dropped = normalize_draft(
            {
                "conclusion": "ok",
                "metrics": [
                    {"name": "total_units_sold", "value": "约一万", "unit": "units"},
                    {"name": "order_count", "value": "2", "unit": "orders"},
                ],
            },
            query="q",
        )
        assert [m.name for m in draft.metrics] == ["order_count"]
        assert dropped and "invalid_value" in dropped[0]

    def test_money_metric_without_currency_is_dropped(self) -> None:
        draft, dropped = normalize_draft(
            {
                "conclusion": "ok",
                "metrics": [
                    {"name": "total_revenue", "value": "28.00", "unit": "money"},
                    {"name": "order_count", "value": "2", "unit": "orders"},
                ],
            },
            query="q",
        )
        assert [m.name for m in draft.metrics] == ["order_count"]
        assert dropped and "money_without_currency" in dropped[0]

    def test_server_owned_fields_are_ignored(self) -> None:
        draft, _ = normalize_draft(
            {
                "query": "模型抄错的问题",
                "status": "degraded",
                "conclusion": "ok",
                "evidence_bundle": {"items": "garbage"},
                "created_at": "not-a-date",
            },
            query="用户真正的问题",
        )
        assert draft.query == "用户真正的问题"
        assert draft.status == "complete" or draft.status == ""  # 服务器接管
        assert not hasattr(draft, "evidence_bundle") or draft.evidence_bundle is None


# ---------------------------------------------------------------------------
# 4. 解析：容忍叙述、围栏、缺字段
# ---------------------------------------------------------------------------


class TestParseDraft:
    def test_accepts_inference_without_evidence_ids_at_draft_stage(self) -> None:
        result = parse_draft(
            json.dumps(
                {
                    "conclusion": "ok",
                    "sections": [{"kind": "inference", "text": "猜测", "evidence_ids": []}],
                },
                ensure_ascii=False,
            ),
            query="q",
        )
        assert result.draft is not None
        assert result.draft.sections[0].kind == "inference"

    def test_picks_last_valid_report_after_prose(self) -> None:
        text = "我先查了数据。{不是JSON} 最终报告：" + _report_json()
        result = parse_draft(text, query="q")
        assert result.draft is not None
        assert result.draft.conclusion.startswith("近 7 天")

    def test_returns_none_for_plain_prose(self) -> None:
        result = parse_draft("数据不足，无法给出结论。", query="q")
        assert result.draft is None
        assert result.candidates == 0


# ---------------------------------------------------------------------------
# 5. 归属：推断引用可解析，未知引用才降级
# ---------------------------------------------------------------------------


class TestFinalizeReport:
    def test_inference_with_real_id_survives(self) -> None:
        draft = parse_draft(_report_json(), query="销量怎么样？").draft
        assert draft is not None
        report = finalize_report(draft, [_sales_message()], query="销量怎么样？")
        assert report is not None
        assert report.status == ReportStatus.complete
        inference = [s for s in report.sections if s.kind == "inference"]
        assert len(inference) == 1
        assert inference[0].evidence_ids == (
            f"sales.{PRODUCT_ID}.2026-12-01.2026-12-07.total_units_sold",
        )
        assert [m.evidence_id for m in report.metrics] == [
            f"sales.{PRODUCT_ID}.2026-12-01.2026-12-07.total_units_sold"
        ]

    def test_inference_citing_bare_metric_name_resolves_when_unique(self) -> None:
        draft = parse_draft(
            _report_json(
                sections=[
                    {
                        "kind": "inference",
                        "text": "推断",
                        "evidence_ids": ["total_units_sold"],
                    }
                ]
            ),
            query="q",
        ).draft
        assert draft is not None
        report = finalize_report(draft, [_sales_message()], query="q")
        assert report is not None
        assert report.sections[0].kind == "inference"

    def test_unknown_reference_demotes_to_limitation_but_keeps_text(self) -> None:
        draft = parse_draft(
            _report_json(
                sections=[
                    {"kind": "inference", "text": "无来源的推断", "evidence_ids": ["ev-1"]}
                ]
            ),
            query="q",
        ).draft
        assert draft is not None
        report = finalize_report(draft, [_sales_message()], query="q")
        assert report is not None
        assert report.sections[0].kind == "limitation"
        assert "无来源的推断" in report.sections[0].text
        assert report.status == ReportStatus.partial

    def test_dropped_metric_is_reported_as_limitation(self) -> None:
        draft = parse_draft(
            _report_json(
                metrics=[
                    {"name": "total_revenue", "value": "999", "unit": "money", "currency": "CNY"}
                ]
            ),
            query="q",
        ).draft
        assert draft is not None
        report = finalize_report(draft, [_sales_message()], query="q")
        assert report is not None
        assert report.metrics == ()
        assert any(s.kind == "limitation" and "指标" in s.text for s in report.sections)
        assert report.status == ReportStatus.partial


# ---------------------------------------------------------------------------
# 6. 状态由服务器推导
# ---------------------------------------------------------------------------


class TestDeriveStatus:
    def test_degraded_without_evidence(self) -> None:
        assert (
            derive_status(bundle=None, dropped_metrics=(), demoted_sections=0)
            == ReportStatus.degraded
        )

    def test_complete_when_all_evidence_available(self) -> None:
        bundle = build_report_evidence([_sales_message()])
        assert (
            derive_status(bundle=bundle, dropped_metrics=(), demoted_sections=0)
            == ReportStatus.complete
        )

    def test_partial_when_tool_failed(self) -> None:
        bundle = build_report_evidence([_sales_message()])
        guard = ToolCallGuard()

        def failing():
            raise RuntimeError("boom")

        guard.invoke("query_product_sales", {"x": 1}, failing)
        assert (
            derive_status(
                bundle=bundle,
                dropped_metrics=(),
                demoted_sections=0,
                records=guard.records,
            )
            == ReportStatus.partial
        )


# ---------------------------------------------------------------------------
# 7. 价格证据如实标注为指数，不冒充金额
# ---------------------------------------------------------------------------


class TestPriceEvidence:
    def test_price_evidence_is_index_not_currency(self) -> None:
        message = ToolMessage(
            name="query_competitor_snapshots",
            tool_call_id=str(uuid4()),
            content=json.dumps(_price_payload()),
        )
        bundle = build_report_evidence([message])
        assert bundle is not None
        (item,) = bundle.items
        assert item.unit == "price_index"
        assert item.currency is None
        assert item.value == Decimal("88.00")
        assert item.status == "partial"
        assert item.limitations
