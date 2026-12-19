"""真实 LLM 评测检查项：工具调用、报告解析、证据归属与数值接地。

这些检查只依赖 EvalResult（实时 SSE 事件的产物），不调用 LLM，
因此可以在 CI 里用合成结果验证检查逻辑本身。
"""

from decimal import Decimal

from app.domains.analysis.agent_tools import ToolCallRecord
from app.domains.analysis.evidence_schemas import (
    EvidenceBundle,
    EvidenceItem,
    EvidencePeriod,
    SalesEvidenceSource,
)
from app.domains.analysis.report_schemas import (
    AnalysisReport,
    ReportMetric,
    ReportSection,
    ReportStatus,
)
from datetime import UTC, datetime
from evals.live import (
    check_answer_parseable,
    check_evidence_grounding,
    check_tool_arguments_accepted,
    check_tool_names_whitelisted,
    count_ungrounded_numbers,
)
from evals.runner import EvalResult

PU_ID = "11111111-1111-1111-1111-111111111111"


def _evidence_bundle() -> EvidenceBundle:
    start = datetime(2026, 12, 1, tzinfo=UTC)
    item = EvidenceItem(
        id=f"sales.{PU_ID}.2026-12-01.2026-12-07.total_units_sold",
        metric="total_units_sold",
        subject_id=PU_ID,
        definition="units sold",
        period=EvidencePeriod(start=start, end=start),
        value=Decimal("3"),
        unit="units",
        source=SalesEvidenceSource(kind="sales_orders"),
        status="available",
    )
    return EvidenceBundle(items=(item,))


def _report(**overrides) -> AnalysisReport:
    payload = {
        "query": "销量怎么样？",
        "status": ReportStatus.complete,
        "conclusion": "近 7 天销量为 3 件。",
        "metrics": (
            ReportMetric(
                name="total_units_sold",
                value="3",
                unit="units",
                evidence_id=f"sales.{PU_ID}.2026-12-01.2026-12-07.total_units_sold",
            ),
        ),
        "sections": (
            ReportSection(
                kind="inference",
                text="销量偏低。",
                evidence_ids=(
                    f"sales.{PU_ID}.2026-12-01.2026-12-07.total_units_sold",
                ),
            ),
        ),
        "evidence_bundle": _evidence_bundle(),
    }
    payload.update(overrides)
    return AnalysisReport(**payload)


def _result(
    *,
    report: AnalysisReport | None = None,
    records: list[ToolCallRecord] | None = None,
    answer: str = "",
) -> EvalResult:
    events = [
        {"event": "done", "data": {"answer": answer, "structured": report is not None}}
    ]
    return EvalResult(
        case_id="A01",
        query="销量怎么样？",
        report=report,
        tool_records=records or [],
        raw_events=events,
    )


def _record(tool: str, status: str = "ok", code: str | None = None) -> ToolCallRecord:
    return ToolCallRecord(tool=tool, status=status, code=code)


class TestAnswerParseable:
    def test_report_present_passes(self) -> None:
        check = check_answer_parseable(_result(report=_report()))
        assert check.passed

    def test_missing_report_fails_with_answer_excerpt(self) -> None:
        check = check_answer_parseable(_result(answer="模型没有输出 JSON"))
        assert not check.passed
        assert "JSON" in check.detail or "未产出" in check.detail


class TestToolCalls:
    def test_whitelisted_tools_pass(self) -> None:
        check = check_tool_names_whitelisted(
            _result(records=[_record("query_product_sales")])
        )
        assert check.passed

    def test_invented_tool_fails(self) -> None:
        check = check_tool_names_whitelisted(
            _result(records=[_record("delete_all_products")])
        )
        assert not check.passed
        assert "delete_all_products" in check.detail

    def test_tool_error_means_bad_arguments(self) -> None:
        check = check_tool_arguments_accepted(
            _result(
                records=[
                    _record("query_product_sales", status="error", code="invalid_argument")
                ]
            )
        )
        assert not check.passed
        assert "invalid_argument" in check.detail

    def test_all_ok_passes(self) -> None:
        assert check_tool_arguments_accepted(
            _result(records=[_record("query_product_sales"), _record("calculate_sales_change")])
        ).passed


class TestEvidenceGrounding:
    def test_consistent_report_passes(self) -> None:
        assert check_evidence_grounding(_result(report=_report())).passed

    def test_no_evidence_fails(self) -> None:
        report = _report(evidence_bundle=None, metrics=())
        check = check_evidence_grounding(_result(report=report))
        assert not check.passed

    def test_metric_without_evidence_id_fails(self) -> None:
        report = _report(
            metrics=(ReportMetric(name="total_units_sold", value="3", unit="units"),)
        )
        check = check_evidence_grounding(_result(report=report))
        assert not check.passed
        assert "指标" in check.detail


class TestNumericGrounding:
    def test_number_in_evidence_is_grounded(self) -> None:
        ungrounded = count_ungrounded_numbers(
            "近 7 天销量为 3 件。",
            report=_report(),
            tool_records=[],
            context="近 7 天销量怎么样？",
        )
        assert ungrounded == []

    def test_number_not_in_evidence_is_reported(self) -> None:
        ungrounded = count_ungrounded_numbers(
            "近 7 天销量为 99 件。",
            report=_report(),
            tool_records=[],
            context="近 7 天销量怎么样？",
        )
        assert ungrounded == ["99"]

    def test_number_from_tool_raw_data_is_grounded(self) -> None:
        record = ToolCallRecord(
            tool="query_product_sales",
            status="ok",
            raw_data={"total_revenue": "28.00", "total_units_sold": 3},
        )
        ungrounded = count_ungrounded_numbers(
            "销售额 28.00 元，销量 3 件。", report=None, tool_records=[record]
        )
        assert ungrounded == []
