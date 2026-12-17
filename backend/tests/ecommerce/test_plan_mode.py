"""EC-058 计划执行模式测试。

覆盖三块：

1. plan_schemas 的纯函数：解析、校验、执行检查、历史压缩、结果截断；
2. AnalysisAgentService 的 UsageTracker 和模式回退；
3. 确定性 runner 在 plan 模式下的整图执行（含多轮上下文与 SSE 事件）。
"""

import json

import pytest
from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from pydantic import BaseModel

from app.domains.analysis.analysis_agent_service import (
    AnalysisAgentService,
    UsageTracker,
)
from app.domains.analysis.plan_schemas import (
    AnalysisPlan,
    PlanStep,
    compact_history,
    format_step_results,
    inspect_plan_results,
    parse_plan,
    plan_to_ai_message,
    validate_plan,
)
from evals.cases import CASES_BY_ID
from evals.runner import run_case_deterministic


# ---------------------------------------------------------------------------
# 测试替身
# ---------------------------------------------------------------------------


class _SalesArgs(BaseModel):
    product_id: str
    date_from: str


class _FakeTool:
    """最小工具替身：validate_plan 只依赖 name 和 args_schema。"""

    def __init__(self, name: str) -> None:
        self.name = name
        self.description = f"{name} 的说明"
        self.args_schema = _SalesArgs


def _tool_message(payload: dict, name: str = "query_product_sales") -> ToolMessage:
    return ToolMessage(content=json.dumps(payload), tool_call_id="call_1", name=name)


# ---------------------------------------------------------------------------
# 计划解析
# ---------------------------------------------------------------------------


class TestParsePlan:
    def test_parse_plain_json(self) -> None:
        text = json.dumps(
            {
                "intent": "查销量",
                "steps": [
                    {"tool": "query_product_sales", "args": {"product_id": "p1"}, "purpose": "查销量"}
                ],
            }
        )
        result = parse_plan(text)
        assert result.plan is not None
        assert result.plan.intent == "查销量"
        assert result.plan.steps[0].tool == "query_product_sales"

    def test_parse_fenced_json(self) -> None:
        text = '```json\n{"intent": "x", "steps": []}\n```'
        result = parse_plan(text)
        assert result.plan is not None
        assert result.plan.steps == []

    def test_parse_invalid_returns_error(self) -> None:
        result = parse_plan("这不是 JSON")
        assert result.plan is None
        assert result.error

    def test_parse_empty_returns_error(self) -> None:
        result = parse_plan("   ")
        assert result.plan is None


# ---------------------------------------------------------------------------
# 计划校验
# ---------------------------------------------------------------------------


class TestValidatePlan:
    def _plan(self, *steps: PlanStep) -> AnalysisPlan:
        return AnalysisPlan(intent="test", steps=list(steps))

    def test_valid_plan_kept(self) -> None:
        tools = {"query_product_sales": _FakeTool("query_product_sales")}
        plan = self._plan(
            PlanStep(tool="query_product_sales", args={"product_id": "p1", "date_from": "2026-01-01"})
        )
        kept, reasons = validate_plan(plan, tools_by_name=tools)
        assert len(kept.steps) == 1
        assert reasons == []

    def test_unknown_tool_dropped(self) -> None:
        plan = self._plan(PlanStep(tool="drop_database", args={}))
        kept, reasons = validate_plan(plan, tools_by_name={})
        assert kept.steps == []
        assert any("unknown_tool" in r for r in reasons)

    def test_identity_argument_dropped(self) -> None:
        tools = {"query_product_sales": _FakeTool("query_product_sales")}
        plan = self._plan(
            PlanStep(
                tool="query_product_sales",
                args={"product_id": "p1", "date_from": "2026-01-01", "owner_id": "x"},
            )
        )
        kept, reasons = validate_plan(plan, tools_by_name=tools)
        assert kept.steps == []
        assert any("identity_argument" in r for r in reasons)

    def test_invalid_args_dropped(self) -> None:
        tools = {"query_product_sales": _FakeTool("query_product_sales")}
        plan = self._plan(PlanStep(tool="query_product_sales", args={}))
        kept, reasons = validate_plan(plan, tools_by_name=tools)
        assert kept.steps == []
        assert any("invalid_args" in r for r in reasons)

    def test_duplicate_step_dropped(self) -> None:
        tools = {"query_product_sales": _FakeTool("query_product_sales")}
        step = PlanStep(
            tool="query_product_sales",
            args={"product_id": "p1", "date_from": "2026-01-01"},
        )
        kept, reasons = validate_plan(self._plan(step, step), tools_by_name=tools)
        assert len(kept.steps) == 1
        assert any("duplicate_step" in r for r in reasons)

    def test_step_limit(self) -> None:
        tools = {"query_product_sales": _FakeTool("query_product_sales")}
        steps = [
            PlanStep(
                tool="query_product_sales",
                args={"product_id": f"p{i}", "date_from": "2026-01-01"},
            )
            for i in range(10)
        ]
        kept, reasons = validate_plan(self._plan(*steps), tools_by_name=tools)
        assert len(kept.steps) == 6
        assert "plan_step_limit" in reasons


class TestPlanToAiMessage:
    def test_tool_calls_preserve_order(self) -> None:
        plan = AnalysisPlan(
            intent="x",
            steps=[
                PlanStep(tool="a", args={}),
                PlanStep(tool="b", args={}),
            ],
        )
        message = plan_to_ai_message(plan)
        assert [call["name"] for call in message.tool_calls] == ["a", "b"]
        assert len({call["id"] for call in message.tool_calls}) == 2


# ---------------------------------------------------------------------------
# 执行检查与结果压缩
# ---------------------------------------------------------------------------


class TestInspectPlanResults:
    def test_all_empty_triggers_replan(self) -> None:
        messages = [
            _tool_message({"ok": True, "is_empty": True, "data": None}),
        ]
        check = inspect_plan_results(messages)
        assert check.needs_replan
        assert "empty_result" in check.reasons

    def test_internal_error_does_not_replan(self) -> None:
        messages = [
            _tool_message({"ok": False, "code": "internal_error"}),
        ]
        check = inspect_plan_results(messages)
        assert not check.needs_replan

    def test_invalid_argument_triggers_replan(self) -> None:
        messages = [
            _tool_message({"ok": False, "code": "invalid_argument"}),
        ]
        check = inspect_plan_results(messages)
        assert check.needs_replan
        assert any("invalid_argument" in r for r in check.reasons)

    def test_non_empty_result_does_not_replan(self) -> None:
        messages = [
            _tool_message({"ok": True, "is_empty": False, "data": {"total": 3}}),
        ]
        check = inspect_plan_results(messages)
        assert not check.needs_replan

    def test_empty_input_no_replan(self) -> None:
        check = inspect_plan_results([])
        assert not check.needs_replan
        assert check.checked == 0

    def test_knowledge_tool_empty_is_not_replanned(self) -> None:
        """知识库无命中是合法结果，不应触发重规划。"""
        messages = [
            _tool_message(
                {"ok": True, "is_empty": True, "data": None}, name="search_knowledge"
            )
        ]
        check = inspect_plan_results(
            messages, skip_empty_tools=frozenset({"search_knowledge"})
        )
        assert not check.needs_replan
        assert check.reasons == ["empty_result_expected"]

    def test_data_tool_empty_still_replans(self) -> None:
        messages = [
            _tool_message(
                {"ok": True, "is_empty": True, "data": None},
                name="query_product_sales",
            )
        ]
        check = inspect_plan_results(
            messages, skip_empty_tools=frozenset({"search_knowledge"})
        )
        assert check.needs_replan


class TestCompactHistory:
    def test_skips_tool_and_current_query(self) -> None:
        messages = [
            SystemMessage(content="sys"),
            HumanMessage(content="上一轮问题"),
            AIMessage(content="上一轮结论"),
            ToolMessage(content="{}", tool_call_id="c1"),
            HumanMessage(content="当前问题"),
        ]
        text = compact_history(messages, current_query="当前问题")
        assert "上一轮问题" in text
        assert "上一轮结论" in text
        assert "当前问题" not in text
        assert "sys" not in text

    def test_empty_history(self) -> None:
        assert compact_history([], current_query="x") == ""


class TestFormatStepResults:
    def test_truncates_long_payload(self) -> None:
        plan = AnalysisPlan(intent="x", steps=[PlanStep(tool="t", purpose="目的")])
        message = _tool_message({"ok": True, "data": "x" * 5000}, name="t")
        text = format_step_results(message and [message], plan, max_chars=100)
        assert "已截断" in text
        assert "目的" in text

    def test_total_budget(self) -> None:
        plan = AnalysisPlan(
            intent="x", steps=[PlanStep(tool="t"), PlanStep(tool="t")]
        )
        messages = [
            _tool_message({"ok": True, "data": "a" * 500}, name="t"),
            _tool_message({"ok": True, "data": "b" * 500}, name="t"),
        ]
        text = format_step_results(
            messages, plan, max_chars=400, total_chars=500
        )
        assert "长度上限省略" in text

    def test_evidence_ids_survive_truncation(self) -> None:
        """证据 ID 前置展示：正文被截断也不能丢证据。"""
        plan = AnalysisPlan(intent="x", steps=[PlanStep(tool="t")])
        payload = {
            "ok": True,
            "evidence_ids": ["sales.p1.2026-01-01.2026-01-07.total_units_sold"],
            "data": "x" * 5000,
        }
        text = format_step_results(
            [_tool_message(payload, name="t")], plan, max_chars=100
        )
        assert "证据 ID" in text
        assert "sales.p1" in text
        assert "已截断" in text


# ---------------------------------------------------------------------------
# UsageTracker 与模式回退
# ---------------------------------------------------------------------------


class TestUsageTracker:
    def test_records_usage_metadata(self) -> None:
        tracker = UsageTracker()
        tracker.record(
            AIMessage(
                content="",
                usage_metadata={
                    "input_tokens": 100,
                    "output_tokens": 20,
                    "total_tokens": 120,
                },
            )
        )
        assert tracker.model_calls == 1
        assert tracker.input_tokens == 100
        assert tracker.output_tokens == 20
        assert tracker.as_dict()["total_tokens"] == 120

    def test_falls_back_to_response_metadata(self) -> None:
        tracker = UsageTracker()
        message = AIMessage(content="")
        message.response_metadata = {
            "token_usage": {"prompt_tokens": 50, "completion_tokens": 10}
        }
        tracker.record(message)
        assert tracker.input_tokens == 50
        assert tracker.output_tokens == 10

    def test_missing_usage_only_counts_call(self) -> None:
        tracker = UsageTracker()
        tracker.record(AIMessage(content="x"))
        assert tracker.model_calls == 1
        assert tracker.input_tokens == 0


class TestModeResolution:
    def test_default_is_react(self) -> None:
        assert AnalysisAgentService(mode="react").mode == "react"

    def test_plan_mode(self) -> None:
        assert AnalysisAgentService(mode="plan").mode == "plan"

    def test_invalid_mode_falls_back(self) -> None:
        assert AnalysisAgentService(mode="bogus").mode == "react"


# ---------------------------------------------------------------------------
# 确定性 runner：计划模式整图执行
# ---------------------------------------------------------------------------


class TestPlanModeRunner:
    def test_single_turn_runs_and_emits_plan(self) -> None:
        case = CASES_BY_ID["A01"]
        result = run_case_deterministic(case, mode="plan")
        assert result.error is None, result.error
        assert result.agent_mode == "plan"

        # 计划事件先于工具调用
        event_names = [event["event"] for event in result.raw_events]
        assert "plan" in event_names
        plan_event = next(
            event for event in result.raw_events if event["event"] == "plan"
        )
        assert plan_event["data"]["steps"]

        # 计划模式每轮固定 2 次模型调用（计划 + 成文）
        assert result.usage["model_calls"] == 2
        assert {record["node"] for record in result.model_inputs} == {
            "plan",
            "synthesize",
        }
        assert {record.tool for record in result.tool_records} >= case.expected_tools

    def test_multi_turn_plan_input_carries_history(self) -> None:
        case = CASES_BY_ID["G01"]
        result = run_case_deterministic(case, mode="plan")
        assert result.error is None, result.error

        second_turn_plan_inputs = [
            record
            for record in result.model_inputs
            if record["turn"] == 1 and record["node"] == "plan"
        ]
        assert second_turn_plan_inputs
        joined = "\n".join(
            message["text"]
            for record in second_turn_plan_inputs
            for message in record["messages"]
        )
        assert case.query in joined
        assert case.followups[0] in joined

    def test_react_mode_usage_recorded(self) -> None:
        case = CASES_BY_ID["A01"]
        result = run_case_deterministic(case, mode="react")
        assert result.error is None
        assert result.agent_mode == "react"
        assert result.usage["model_calls"] >= 2
        assert "plan" not in {record["node"] for record in result.model_inputs}
