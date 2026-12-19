"""报告链路金标语料执行：确定性验证报告解析、证据归属与状态推导。"""

import pytest

from evals.report_cases import CASES_BY_ID, REPORT_CASES, run_report_case


@pytest.mark.parametrize(
    "case", REPORT_CASES, ids=[case.id for case in REPORT_CASES]
)
def test_report_case(case) -> None:
    report = run_report_case(case)
    assert report is not None, f"{case.id} 未产出结构化报告：{case.description}"

    if case.expected_status is not None:
        assert report.status.value == case.expected_status, (
            f"{case.id} 状态不符：{case.description}"
        )
    if case.expected_metric_count is not None:
        assert len(report.metrics) == case.expected_metric_count, (
            f"{case.id} 指标数量不符：{case.description}"
        )
    if case.expected_metrics:
        assert tuple(metric.name for metric in report.metrics) == case.expected_metrics
    if case.inference_survives is not None:
        survived = any(section.kind == "inference" for section in report.sections)
        assert survived == case.inference_survives, (
            f"{case.id} 推断归属结果不符：{case.description}"
        )
    if case.limitation_contains is not None:
        assert any(
            case.limitation_contains in section.text
            for section in report.sections
            if section.kind == "limitation"
        ), f"{case.id} 缺少限制说明：{case.description}"


def test_corpus_covers_all_statuses() -> None:
    statuses = {case.expected_status for case in REPORT_CASES if case.expected_status}
    assert statuses == {"complete", "partial", "degraded"}


def test_corpus_ids_unique() -> None:
    assert len(CASES_BY_ID) == len(REPORT_CASES)
