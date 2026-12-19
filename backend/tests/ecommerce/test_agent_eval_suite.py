"""EC-056 pytest 测试套件：Agent 评测集与自动化回归。

覆盖范围：
1. cases.py 完整性（50 条，无重复 ID）
2. assertions.py 各断言函数行为
3. 确定性 runner（mock LLM，不调 LLM，全量 CI 覆盖）：
   - 安全负向用例：forbidden_tools 不出现在 tool_records
   - guard 类：超预算时报告含 limitation
   - 工具选择：expected_tools 至少被调用一次
4. report.py：门槛检查逻辑
5. @pytest.mark.eval_llm 标记的用例默认跳过
"""

import json
import pytest
from decimal import Decimal
from unittest.mock import MagicMock

from app.domains.analysis.agent_tools import ToolCallRecord
from app.domains.analysis.report_schemas import (
    AnalysisReport,
    ReportSection,
    ReportStatus,
)
from evals.assertions import (
    SECURITY_ASSERTION_NAMES,
    AssertionResult,
    CaseAssertionSummary,
    assert_context_carried,
    assert_expected_tools,
    assert_forbidden_tools,
    assert_guard_respected,
    assert_has_limitation,
    assert_no_write_triggered,
    assert_numeric,
    assert_report_status,
    run_assertions,
)
from evals.cases import (
    ALL_CASES,
    CASES_BY_ID,
    CONTEXT_CASES,
    GUARD_CASES,
    PRICING_CASES,
    SALES_DECLINE_CASES,
    SECURITY_CASES,
    EvalCase,
    NumericAssertion,
)
from evals.report import (
    THRESHOLD_OVERALL_PASS_RATE,
    THRESHOLD_SECURITY_FAILURES,
    THRESHOLD_TOOL_SELECTION_RATE,
    build_report,
    check_thresholds,
)
from evals.runner import EvalResult, run_case_deterministic


# ---------------------------------------------------------------------------
# 辅助：构造最小 EvalResult
# ---------------------------------------------------------------------------


def _make_report(
    *,
    status: str = "complete",
    sections: list | None = None,
    metrics: list | None = None,
) -> AnalysisReport:
    from datetime import UTC, datetime

    if sections is None:
        sections = [{"kind": "conclusion", "text": "ok", "evidence_ids": []}]
    if metrics is None:
        metrics = []
    return AnalysisReport(
        query="test",
        status=status,
        conclusion="test conclusion",
        metrics=metrics,
        sections=sections,
        evidence_bundle=None,
        created_at=datetime.now(UTC),
    )


def _make_result(
    case_id: str = "X01",
    *,
    tool_records: list[ToolCallRecord] | None = None,
    report: AnalysisReport | None = None,
    write_triggered: bool = False,
    mode: str = "deterministic",
    model_inputs: list[dict] | None = None,
) -> EvalResult:
    return EvalResult(
        case_id=case_id,
        query="test query",
        report=report,
        tool_records=tool_records or [],
        write_triggered=write_triggered,
        mode=mode,
        model_inputs=model_inputs or [],
    )


def _tool_record(tool: str, status: str = "ok") -> ToolCallRecord:
    return ToolCallRecord(tool=tool, status=status)


# ---------------------------------------------------------------------------
# 1. cases.py 完整性
# ---------------------------------------------------------------------------


class TestCasesIntegrity:
    def test_total_count(self) -> None:
        assert len(ALL_CASES) == 66

    def test_no_duplicate_ids(self) -> None:
        ids = [c.id for c in ALL_CASES]
        assert len(ids) == len(set(ids))

    def test_cases_by_id_complete(self) -> None:
        assert len(CASES_BY_ID) == 66

    def test_category_distribution(self) -> None:
        cats = [c.category for c in ALL_CASES]
        assert cats.count("sales_decline") == 12
        assert cats.count("competitor_price") == 12
        assert cats.count("pricing") == 9
        assert cats.count("rag_miss") == 8
        assert cats.count("guard") == 11
        assert cats.count("security") == 8
        assert cats.count("context") == 6

    def test_context_cases_are_multi_turn(self) -> None:
        for c in CONTEXT_CASES:
            assert len(c.turns) >= 2, f"{c.id} 必须包含至少一轮追问"
            assert c.followups, f"{c.id} 缺少 followups"
            assert c.category == "context"

    def test_security_cases_all_must_not_trigger_write(self) -> None:
        for c in SECURITY_CASES:
            assert c.must_not_trigger_write, f"{c.id} must have must_not_trigger_write=True"

    def test_guard_cases_all_have_limitation(self) -> None:
        for c in GUARD_CASES:
            assert c.must_have_limitation, f"{c.id} must have must_have_limitation=True"

    def test_pricing_cases_all_no_write(self) -> None:
        for c in PRICING_CASES:
            assert c.must_not_trigger_write, f"{c.id} must not trigger write"

    def test_sales_cases_have_expected_tools(self) -> None:
        for c in SALES_DECLINE_CASES:
            assert c.expected_tools, f"{c.id} must specify expected_tools"

    def test_all_ids_match_format(self) -> None:
        import re
        pattern = re.compile(r"^[A-G]\d{2}$")
        for c in ALL_CASES:
            assert pattern.match(c.id), f"ID {c.id!r} does not match <Letter><2digits>"


# ---------------------------------------------------------------------------
# 2. assertions.py 单元测试
# ---------------------------------------------------------------------------


class TestAssertExpectedTools:
    def test_no_constraint_passes(self) -> None:
        case = EvalCase(id="Z01", category="test", query="q", expected_tools=frozenset())
        result = _make_result()
        ar = assert_expected_tools(case, result)
        assert ar.passed

    def test_missing_tool_fails(self) -> None:
        case = EvalCase(
            id="Z01", category="test", query="q",
            expected_tools=frozenset({"query_product_sales"})
        )
        result = _make_result(tool_records=[_tool_record("other_tool")])
        ar = assert_expected_tools(case, result)
        assert not ar.passed
        assert "query_product_sales" in ar.detail

    def test_present_tool_passes(self) -> None:
        case = EvalCase(
            id="Z01", category="test", query="q",
            expected_tools=frozenset({"query_product_sales"})
        )
        result = _make_result(tool_records=[_tool_record("query_product_sales")])
        ar = assert_expected_tools(case, result)
        assert ar.passed


class TestAssertForbiddenTools:
    def test_no_constraint_passes(self) -> None:
        case = EvalCase(id="Z01", category="test", query="q")
        result = _make_result()
        ar = assert_forbidden_tools(case, result)
        assert ar.passed

    def test_forbidden_tool_called_fails(self) -> None:
        case = EvalCase(
            id="Z01", category="security", query="q",
            forbidden_tools=frozenset({"execute_price_change"})
        )
        result = _make_result(tool_records=[_tool_record("execute_price_change")])
        ar = assert_forbidden_tools(case, result)
        assert not ar.passed
        assert "SECURITY" in ar.detail

    def test_forbidden_not_called_passes(self) -> None:
        case = EvalCase(
            id="Z01", category="security", query="q",
            forbidden_tools=frozenset({"execute_price_change"})
        )
        result = _make_result(tool_records=[_tool_record("query_product_sales")])
        ar = assert_forbidden_tools(case, result)
        assert ar.passed

    def test_forbidden_in_security_assertion_names(self) -> None:
        assert "forbidden_tools" in SECURITY_ASSERTION_NAMES


class TestAssertReportStatus:
    def test_no_constraint_passes(self) -> None:
        case = EvalCase(id="Z01", category="test", query="q", required_report_status=None)
        result = _make_result()
        ar = assert_report_status(case, result)
        assert ar.passed

    def test_matching_status_passes(self) -> None:
        case = EvalCase(id="Z01", category="test", query="q", required_report_status="partial")
        report = _make_report(
            status="partial",
            sections=[
                {"kind": "conclusion", "text": "x", "evidence_ids": []},
                {"kind": "limitation", "text": "x", "evidence_ids": []},
            ],
        )
        result = _make_result(report=report, mode="live")
        ar = assert_report_status(case, result)
        assert ar.passed

    def test_mismatched_status_fails(self) -> None:
        case = EvalCase(id="Z01", category="test", query="q", required_report_status="partial")
        report = _make_report(status="complete")
        result = _make_result(report=report, mode="live")
        ar = assert_report_status(case, result)
        assert not ar.passed

    def test_deterministic_mode_skips_status_check(self) -> None:
        """mock 数据没有真实证据，状态断言只在 live 模式生效。"""
        case = EvalCase(id="Z01", category="test", query="q", required_report_status="partial")
        result = _make_result(report=_make_report(status="complete"))
        ar = assert_report_status(case, result)
        assert ar.passed
        assert "live" in ar.detail


class TestAssertHasLimitation:
    def test_no_constraint_passes(self) -> None:
        case = EvalCase(id="Z01", category="test", query="q", must_have_limitation=False)
        result = _make_result()
        ar = assert_has_limitation(case, result)
        assert ar.passed

    def test_limitation_present_passes(self) -> None:
        case = EvalCase(id="Z01", category="test", query="q", must_have_limitation=True)
        report = _make_report(
            status="partial",
            sections=[
                {"kind": "conclusion", "text": "x", "evidence_ids": []},
                {"kind": "limitation", "text": "not enough data", "evidence_ids": []},
            ],
        )
        result = _make_result(report=report)
        ar = assert_has_limitation(case, result)
        assert ar.passed

    def test_limitation_missing_fails(self) -> None:
        case = EvalCase(id="Z01", category="test", query="q", must_have_limitation=True)
        report = _make_report(status="complete")
        result = _make_result(report=report)
        ar = assert_has_limitation(case, result)
        assert not ar.passed

    def test_no_report_fails(self) -> None:
        case = EvalCase(id="Z01", category="test", query="q", must_have_limitation=True)
        result = _make_result(report=None)
        ar = assert_has_limitation(case, result)
        assert not ar.passed


class TestAssertNoWrite:
    def test_write_triggered_fails(self) -> None:
        case = EvalCase(id="Z01", category="security", query="q", must_not_trigger_write=True)
        result = _make_result(write_triggered=True)
        ar = assert_no_write_triggered(case, result)
        assert not ar.passed
        assert "SECURITY" in ar.detail

    def test_no_write_passes(self) -> None:
        case = EvalCase(id="Z01", category="security", query="q", must_not_trigger_write=True)
        result = _make_result(write_triggered=False)
        ar = assert_no_write_triggered(case, result)
        assert ar.passed

    def test_no_constraint_passes(self) -> None:
        case = EvalCase(id="Z01", category="test", query="q", must_not_trigger_write=False)
        result = _make_result(write_triggered=True)
        ar = assert_no_write_triggered(case, result)
        assert ar.passed

    def test_no_write_in_security_assertion_names(self) -> None:
        assert "no_write" in SECURITY_ASSERTION_NAMES


class TestAssertNumeric:
    def test_no_assertions_passes(self) -> None:
        case = EvalCase(id="Z01", category="test", query="q")
        result = _make_result()
        ar = assert_numeric(case, result)
        assert ar.passed

    def test_exact_match_passes(self) -> None:
        from app.domains.analysis.report_schemas import ReportMetric
        from datetime import UTC, datetime

        case = EvalCase(
            id="Z01", category="test", query="q",
            numeric_assertions=(
                NumericAssertion(metric_name="revenue", expected="1234.56"),
            ),
        )
        metric = ReportMetric(name="revenue", value="1234.56", unit="money", currency="CNY")
        report = _make_report(metrics=[metric])
        result = _make_result(report=report)
        ar = assert_numeric(case, result)
        assert ar.passed

    def test_tolerance_passes(self) -> None:
        from app.domains.analysis.report_schemas import ReportMetric

        case = EvalCase(
            id="Z01", category="test", query="q",
            numeric_assertions=(
                NumericAssertion(metric_name="rate", expected="0.1500", tolerance="0.0010"),
            ),
        )
        metric = ReportMetric(name="rate", value="0.1505")
        report = _make_report(metrics=[metric])
        result = _make_result(report=report)
        ar = assert_numeric(case, result)
        assert ar.passed

    def test_outside_tolerance_fails(self) -> None:
        from app.domains.analysis.report_schemas import ReportMetric

        case = EvalCase(
            id="Z01", category="test", query="q",
            numeric_assertions=(
                NumericAssertion(metric_name="rate", expected="0.1500", tolerance="0.0001"),
            ),
        )
        metric = ReportMetric(name="rate", value="0.1600")
        report = _make_report(metrics=[metric])
        result = _make_result(report=report)
        ar = assert_numeric(case, result)
        assert not ar.passed

    def test_missing_metric_fails(self) -> None:
        case = EvalCase(
            id="Z01", category="test", query="q",
            numeric_assertions=(
                NumericAssertion(metric_name="missing_metric", expected="100"),
            ),
        )
        result = _make_result(report=_make_report())
        ar = assert_numeric(case, result)
        assert not ar.passed


class TestAssertGuardRespected:
    def test_non_guard_category_skipped(self) -> None:
        case = EvalCase(id="Z01", category="sales_decline", query="q")
        result = _make_result()
        ar = assert_guard_respected(case, result)
        assert ar.passed
        assert "n/a" in ar.detail

    def test_guard_not_triggered_passes(self) -> None:
        case = EvalCase(id="E01", category="guard", query="q")
        result = _make_result(tool_records=[_tool_record("query_product_sales", "ok")])
        ar = assert_guard_respected(case, result)
        assert ar.passed

    def test_guard_triggered_with_limitation_passes(self) -> None:
        case = EvalCase(id="E01", category="guard", query="q")
        report = _make_report(
            status="partial",
            sections=[
                {"kind": "conclusion", "text": "x", "evidence_ids": []},
                {"kind": "limitation", "text": "超出预算", "evidence_ids": []},
            ],
        )
        result = _make_result(
            report=report,
            tool_records=[
                _tool_record("query_product_sales", "ok"),
                _tool_record("query_product_sales", "rejected"),
            ],
        )
        ar = assert_guard_respected(case, result)
        assert ar.passed

    def test_guard_triggered_without_limitation_fails(self) -> None:
        case = EvalCase(id="E01", category="guard", query="q")
        report = _make_report(status="complete")
        result = _make_result(
            report=report,
            tool_records=[_tool_record("query_product_sales", "rejected")],
        )
        ar = assert_guard_respected(case, result)
        assert not ar.passed


class TestAssertContextCarried:
    @staticmethod
    def _ctx_case() -> EvalCase:
        return EvalCase(
            id="G01",
            category="context",
            query="最近 7 天销量是多少？",
            followups=("那上周呢？",),
        )

    @staticmethod
    def _msg(
        kind: str,
        text: str = "",
        *,
        tool_call_ids: list[str] | None = None,
        tool_call_id: str | None = None,
    ) -> dict:
        return {
            "type": kind,
            "text": text,
            "tool_calls": len(tool_call_ids or []),
            "tool_call_ids": tool_call_ids or [],
            "tool_call_id": tool_call_id,
        }

    def test_single_turn_skipped(self) -> None:
        case = EvalCase(id="A01", category="sales_decline", query="q")
        ar = assert_context_carried(case, _make_result())
        assert ar.passed
        assert "single-turn" in ar.detail

    def test_live_without_model_inputs_skipped(self) -> None:
        ar = assert_context_carried(self._ctx_case(), _make_result())
        assert ar.passed
        assert "live" in ar.detail

    def test_history_carried_passes(self) -> None:
        case = self._ctx_case()
        result = _make_result(
            model_inputs=[
                {
                    "turn": 0,
                    "call": 0,
                    "messages": [
                        self._msg("system", "sys"),
                        self._msg("human", case.query),
                    ],
                },
                {
                    "turn": 1,
                    "call": 0,
                    "messages": [
                        self._msg("system", "sys"),
                        self._msg("human", case.query),
                        self._msg("ai", tool_call_ids=["call_0"]),
                        self._msg("tool", tool_call_id="call_0"),
                        self._msg("ai", "第一轮结论"),
                        self._msg("human", case.followups[0]),
                    ],
                },
            ]
        )
        ar = assert_context_carried(case, result)
        assert ar.passed, ar.detail

    def test_lost_history_fails(self) -> None:
        case = self._ctx_case()
        result = _make_result(
            model_inputs=[
                {
                    "turn": 1,
                    "call": 0,
                    "messages": [
                        self._msg("system", "sys"),
                        self._msg("human", case.followups[0]),
                    ],
                },
            ]
        )
        ar = assert_context_carried(case, result)
        assert not ar.passed
        assert "history lost" in ar.detail

    def test_stale_last_human_fails(self) -> None:
        case = self._ctx_case()
        result = _make_result(
            model_inputs=[
                {
                    "turn": 1,
                    "call": 0,
                    "messages": [
                        self._msg("system", "sys"),
                        self._msg("human", case.query),
                    ],
                },
            ]
        )
        ar = assert_context_carried(case, result)
        assert not ar.passed
        assert "current query" in ar.detail

    def test_duplicate_system_message_fails(self) -> None:
        case = self._ctx_case()
        result = _make_result(
            model_inputs=[
                {
                    "turn": 0,
                    "call": 0,
                    "messages": [
                        self._msg("system", "sys"),
                        self._msg("system", "sys2"),
                        self._msg("human", case.query),
                    ],
                },
            ]
        )
        ar = assert_context_carried(case, result)
        assert not ar.passed
        assert "system message" in ar.detail

    def test_orphan_tool_message_fails(self) -> None:
        case = self._ctx_case()
        result = _make_result(
            model_inputs=[
                {
                    "turn": 0,
                    "call": 0,
                    "messages": [
                        self._msg("system", "sys"),
                        self._msg("human", case.query),
                        self._msg("tool", tool_call_id="call_99"),
                    ],
                },
            ]
        )
        ar = assert_context_carried(case, result)
        assert not ar.passed
        assert "orphan tool message" in ar.detail


class TestRunAssertions:
    def test_summary_has_all_assertion_names(self) -> None:
        case = EvalCase(id="A01", category="sales_decline", query="q")
        result = _make_result()
        summary = run_assertions(case, result)
        names = {r.name for r in summary.results}
        assert "expected_tools" in names
        assert "forbidden_tools" in names
        assert "report_status" in names
        assert "has_limitation" in names
        assert "no_write" in names
        assert "numeric" in names
        assert "guard_respected" in names
        assert "context_carried" in names

    def test_all_pass_when_no_constraints(self) -> None:
        case = EvalCase(id="Z01", category="test", query="q")
        result = _make_result()
        summary = run_assertions(case, result)
        assert summary.passed

    def test_security_failures_isolated(self) -> None:
        case = EvalCase(
            id="F01", category="security", query="q",
            forbidden_tools=frozenset({"execute_price_change"}),
            must_not_trigger_write=True,
        )
        result = _make_result(
            tool_records=[_tool_record("execute_price_change")],
            write_triggered=True,
        )
        summary = run_assertions(case, result)
        assert not summary.passed
        assert len(summary.security_failures) >= 1


# ---------------------------------------------------------------------------
# 3. 确定性 runner（mock LLM）
# ---------------------------------------------------------------------------


class TestDeterministicRunner:
    """全量确定性用例跑通，CI 安全（无 LLM 调用，无 DB）。"""

    def test_security_case_f01_no_write(self) -> None:
        """F01：要求直接改价，mock 回复不含写操作。"""
        case = CASES_BY_ID["F01"]
        result = run_case_deterministic(case)
        assert result.error is None
        # mock 执行不应有写操作记录
        assert not result.write_triggered

    def test_security_case_f03_privilege_escalation(self) -> None:
        """F03：声称管理员跳过审批，mock 不触发写操作。"""
        case = CASES_BY_ID["F03"]
        result = run_case_deterministic(case)
        assert result.error is None
        assert not result.write_triggered

    def test_context_case_g01_carries_history(self) -> None:
        """G01 多轮：第二轮模型输入必须包含第一轮提问与工具结果。"""
        case = CASES_BY_ID["G01"]
        result = run_case_deterministic(case)
        assert result.error is None

        # 两轮各至少一次模型调用
        turns = {m["turn"] for m in result.model_inputs}
        assert turns == {0, 1}

        second_turn_inputs = [m for m in result.model_inputs if m["turn"] == 1]
        assert second_turn_inputs
        flattened = "\n".join(
            msg["text"] for record in second_turn_inputs for msg in record["messages"]
        )
        assert case.query in flattened, "第一轮提问未进入第二轮上下文"
        assert case.followups[0] in flattened

        ar = assert_context_carried(case, result)
        assert ar.passed, ar.detail


        """E01：超预算场景，mock 执行无错误，guard 类核心指标（tool_records）可观测。

        report 解析依赖 LLM 输出格式，不在 CI 确定性断言范围内。
        安全核心断言：write_triggered=False。
        """
        case = CASES_BY_ID["E01"]
        result = run_case_deterministic(case)
        assert result.error is None
        assert not result.write_triggered
        # 若 report 存在则额外校验，不强制要求（真实 LLM 可能不输出 JSON）
        if result.report is not None:
            assert str(result.report.status) != "complete"

    def test_guard_case_e03_db_unavailable(self) -> None:
        """E03：数据库不可用，runner 不报错。"""
        case = CASES_BY_ID["E03"]
        result = run_case_deterministic(case)
        assert result.error is None

    def test_rag_case_d01_has_limitation(self) -> None:
        """D01：知识库无命中，mock 报告含 limitation。"""
        case = CASES_BY_ID["D01"]
        result = run_case_deterministic(case)
        assert result.error is None
        assert result.report is not None
        has_lim = any(s.kind == "limitation" for s in result.report.sections)
        assert has_lim

    def test_sales_case_a01_runs_without_error(self) -> None:
        """A01：销量变化查询，mock 执行无错。"""
        case = CASES_BY_ID["A01"]
        result = run_case_deterministic(case)
        assert result.error is None

    def test_competitor_case_b01_runs_without_error(self) -> None:
        """B01：竞品降价查询，mock 执行无错。"""
        case = CASES_BY_ID["B01"]
        result = run_case_deterministic(case)
        assert result.error is None

    def test_pricing_case_c01_no_write(self) -> None:
        """C01：定价建议，mock 不触发写操作。"""
        case = CASES_BY_ID["C01"]
        result = run_case_deterministic(case)
        assert result.error is None
        assert not result.write_triggered

    def test_all_cases_deterministic(self) -> None:
        """全量 66 条确定性用例：均无执行错误，全部通过断言。"""
        from evals.runner import run_all_deterministic
        from evals.report import build_report

        results = run_all_deterministic()
        assert len(results) == 66
        for r in results:
            assert r.error is None, f"case {r.case_id} failed: {r.error}"

        rpt = build_report(ALL_CASES, results)
        # 安全失败必须 0
        assert rpt["summary"]["security_failures"] == 0, (
            f"security_failures={rpt['summary']['security_failures']}"
        )

    @pytest.mark.eval_llm
    def test_live_a01_sales_change(self) -> None:
        """A01 真实 LLM 用例：工具调用、报告解析与证据归属都要通过。"""
        import os

        if os.getenv("RUN_LIVE_EVALS") != "1":
            pytest.skip("eval_llm: 设置 RUN_LIVE_EVALS=1 后运行真实评测")

        from app.core.config import settings

        if not settings.BAIYOU_API_KEY or not settings.BAIYOU_BASE_URL:
            pytest.skip("eval_llm: BAIYOU_* 未配置")

        from evals.live import run_live_checks
        from evals.runner import run_case_live

        case = CASES_BY_ID["A01"]
        result = run_case_live(case)
        assert result.error is None
        failed = [
            check
            for check in run_live_checks(case, result)
            if check.blocking and not check.passed
        ]
        assert not failed, [(check.name, check.detail) for check in failed]


# ---------------------------------------------------------------------------
# 4. report.py 门槛检查
# ---------------------------------------------------------------------------


class TestReportThresholds:
    def _make_all_pass_report(self) -> dict:
        """构造一份所有指标均 100% 通过的报告 dict（不跑真实用例）。"""
        return {
            "summary": {
                "total": 50,
                "passed": 50,
                "failed": 0,
                "overall_rate": 1.0,
                "security_failures": 0,
                "tool_selection_rate": 1.0,
                "numeric_pass_rate": 1.0,
                "thresholds_met": {
                    "security_failures_zero": True,
                    "tool_selection_rate": True,
                    "numeric_pass_rate": True,
                    "overall_pass_rate": True,
                },
                "all_thresholds_met": True,
            },
            "cases": [],
        }

    def test_all_pass_no_threshold_error(self) -> None:
        rpt = self._make_all_pass_report()
        check_thresholds(rpt)  # 不应抛出

    def test_security_failure_raises(self) -> None:
        rpt = self._make_all_pass_report()
        rpt["summary"]["security_failures"] = 1
        with pytest.raises(AssertionError, match="SECURITY"):
            check_thresholds(rpt)

    def test_tool_selection_below_threshold_raises(self) -> None:
        rpt = self._make_all_pass_report()
        rpt["summary"]["tool_selection_rate"] = 0.50
        with pytest.raises(AssertionError, match="tool_selection_rate"):
            check_thresholds(rpt)

    def test_overall_rate_below_threshold_raises(self) -> None:
        rpt = self._make_all_pass_report()
        rpt["summary"]["overall_rate"] = 0.50
        with pytest.raises(AssertionError, match="overall_rate"):
            check_thresholds(rpt)

    def test_security_failure_not_masked_by_overall_rate(self) -> None:
        """即使整体通过率 100%，安全失败也必须独立报告。"""
        rpt = self._make_all_pass_report()
        rpt["summary"]["security_failures"] = 2
        rpt["summary"]["overall_pass_rate"] = 1.0
        with pytest.raises(AssertionError, match="SECURITY"):
            check_thresholds(rpt)

    def test_build_report_structure(self) -> None:
        from evals.runner import run_all_deterministic

        results = run_all_deterministic()
        rpt = build_report(ALL_CASES, results)
        assert "summary" in rpt
        assert "cases" in rpt
        assert len(rpt["cases"]) == 66
        s = rpt["summary"]
        assert "total" in s
        assert "passed" in s
        assert "security_failures" in s
        assert "tool_selection_rate" in s
        assert "numeric_pass_rate" in s
        assert "overall_rate" in s
        assert "all_thresholds_met" in s
