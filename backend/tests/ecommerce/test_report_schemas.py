"""EC-036 报告 DTO 契约测试。

覆盖：
- AnalysisReport 字段完整性与校验
- ReportMetric 字段校验
- ReportSection（结论/推断/建议/限制）
- 证据引用绑定：report.evidence_bundle 可选
- 事实/推断不能无来源
- 建议文本不触发执行（纯文本）
- 结构化报告 JSON 往返序列化
- 缺失证据降级：bundle=None 时 report 仍合法
- 事件大小上限（序列化后字符数）
"""

import json
import uuid
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from app.domains.analysis.report_schemas import (
    AnalysisReport,
    ReportMetric,
    ReportSection,
    ReportStatus,
)

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

_NOW = datetime.now(UTC)
_PRODUCT_ID = uuid.uuid4()


def _minimal_report(**kwargs) -> AnalysisReport:
    defaults: dict = {
        "query": "最近一个月销售趋势如何？",
        "status": ReportStatus.complete,
        "conclusion": "销售额环比增长 20%，主要来源于旗舰商品 A。",
    }
    defaults.update(kwargs)
    return AnalysisReport(**defaults)


# ---------------------------------------------------------------------------
# ReportMetric
# ---------------------------------------------------------------------------


class TestReportMetric:
    def test_minimal_metric(self) -> None:
        m = ReportMetric(name="revenue", value="12000.00", unit="money", currency="CNY")
        assert m.name == "revenue"
        assert m.currency == "CNY"

    def test_non_money_unit_no_currency(self) -> None:
        m = ReportMetric(name="units_sold", value="300", unit="units")
        assert m.currency is None

    def test_money_unit_requires_currency(self) -> None:
        with pytest.raises(ValidationError):
            ReportMetric(name="revenue", value="100.00", unit="money")

    def test_non_money_unit_rejects_currency(self) -> None:
        with pytest.raises(ValidationError):
            ReportMetric(name="units_sold", value="300", unit="units", currency="CNY")

    def test_label_optional(self) -> None:
        m = ReportMetric(name="revenue", value="100", unit="money", currency="CNY")
        assert m.label is None

    def test_label_set(self) -> None:
        m = ReportMetric(
            name="revenue", value="100", unit="money", currency="CNY", label="月收入"
        )
        assert m.label == "月收入"


# ---------------------------------------------------------------------------
# ReportSection
# ---------------------------------------------------------------------------


class TestReportSection:
    def test_conclusion_section(self) -> None:
        s = ReportSection(kind="conclusion", text="整体销售健康。")
        assert s.kind == "conclusion"

    def test_inference_requires_evidence_ids(self) -> None:
        with pytest.raises(ValidationError):
            ReportSection(kind="inference", text="推断：销售上升")

    def test_inference_with_evidence_ids(self) -> None:
        s = ReportSection(
            kind="inference",
            text="推断：销售上升",
            evidence_ids=("ev-1",),
        )
        assert len(s.evidence_ids) == 1

    def test_recommendation_no_evidence_required(self) -> None:
        s = ReportSection(kind="recommendation", text="建议：加大促销投入。")
        assert s.kind == "recommendation"

    def test_recommendation_text_max_length(self) -> None:
        with pytest.raises(ValidationError):
            ReportSection(kind="recommendation", text="x" * 1001)

    def test_limitation_no_evidence_required(self) -> None:
        s = ReportSection(kind="limitation", text="数据仅覆盖 PC 渠道。")
        assert s.kind == "limitation"


# ---------------------------------------------------------------------------
# AnalysisReport
# ---------------------------------------------------------------------------


class TestAnalysisReport:
    def test_minimal_report_valid(self) -> None:
        r = _minimal_report()
        assert r.status == ReportStatus.complete
        assert r.conclusion == "销售额环比增长 20%，主要来源于旗舰商品 A。"

    def test_report_with_metrics(self) -> None:
        m = ReportMetric(
            name="revenue",
            value="12000.00",
            unit="money",
            currency="CNY",
            label="月收入",
        )
        r = _minimal_report(metrics=(m,))
        assert len(r.metrics) == 1
        assert r.metrics[0].name == "revenue"

    def test_report_with_sections(self) -> None:
        sections = (
            ReportSection(kind="conclusion", text="销售上升。"),
            ReportSection(
                kind="inference",
                text="价差是主因。",
                evidence_ids=("ev-1",),
            ),
            ReportSection(kind="recommendation", text="加大促销。"),
            ReportSection(kind="limitation", text="仅含 PC 渠道。"),
        )
        r = _minimal_report(sections=sections)
        assert len(r.sections) == 4

    def test_report_no_bundle_is_valid(self) -> None:
        """证据 bundle 缺失时报告仍合法（降级场景）。"""
        r = _minimal_report(evidence_bundle=None)
        assert r.evidence_bundle is None

    def test_report_query_required(self) -> None:
        with pytest.raises(ValidationError):
            AnalysisReport(
                query="",
                status=ReportStatus.complete,
                conclusion="ok",
            )

    def test_report_conclusion_required(self) -> None:
        with pytest.raises(ValidationError):
            AnalysisReport(
                query="问题",
                status=ReportStatus.complete,
                conclusion="",
            )

    def test_report_partial_status(self) -> None:
        """partial 状态需要至少一个 limitation section 说明限制原因。"""
        r = _minimal_report(
            status=ReportStatus.partial,
            sections=(ReportSection(kind="limitation", text="数据不足，仅含7天。"),),
        )
        assert r.status == ReportStatus.partial

    def test_report_partial_without_limitation_rejected(self) -> None:
        """incomplete 报告缺少 limitation section 时应拒绝。"""
        with pytest.raises(ValidationError):
            _minimal_report(status=ReportStatus.partial)

    def test_report_serializes_to_json(self) -> None:
        r = _minimal_report(
            metrics=(
                ReportMetric(
                    name="revenue", value="12000.00", unit="money", currency="CNY"
                ),
            )
        )
        raw = r.model_dump_json()
        data = json.loads(raw)
        assert data["conclusion"] == r.conclusion
        assert data["metrics"][0]["name"] == "revenue"

    def test_report_roundtrip(self) -> None:
        r = _minimal_report()
        r2 = AnalysisReport.model_validate_json(r.model_dump_json())
        assert r2.conclusion == r.conclusion
        assert r2.status == r.status

    def test_report_serialized_size_under_limit(self) -> None:
        """单报告序列化后不超过 100 KB（SSE 事件大小保护）。"""
        r = _minimal_report()
        assert len(r.model_dump_json()) < 100_000

    def test_report_created_at_defaults_to_utc(self) -> None:
        r = _minimal_report()
        assert r.created_at.tzinfo is not None

    def test_duplicate_metric_names_rejected(self) -> None:
        """同一报告中同名指标不允许重复。"""
        m1 = ReportMetric(name="revenue", value="100", unit="money", currency="CNY")
        m2 = ReportMetric(name="revenue", value="200", unit="money", currency="CNY")
        with pytest.raises(ValidationError):
            _minimal_report(metrics=(m1, m2))
