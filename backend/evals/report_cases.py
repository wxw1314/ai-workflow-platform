"""EC-057 报告链路金标语料。

每条用例模拟一次模型输出的报告 JSON + 本轮工具结果 + 工具执行状态，
确定性验证：指标核对、证据归属、状态推导、限制说明生成。
语料只包含结构化输入，不调用 LLM，可直接在 CI 全量运行。
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from langchain_core.messages import ToolMessage

from app.domains.analysis.agent_tools import ToolCallRecord
from app.domains.analysis.report_evidence import finalize_report
from app.domains.analysis.report_parsing import parse_draft
from app.domains.analysis.report_schemas import AnalysisReport

SALES_PRODUCT_ID = "11111111-1111-1111-1111-111111111111"
SNAPSHOT_ID = "22222222-2222-2222-2222-222222222222"
COMPETITOR_ID = "33333333-3333-3333-3333-333333333333"
SALES_TOTAL_ID = f"sales.{SALES_PRODUCT_ID}.2026-12-01.2026-12-07.total_units_sold"


@dataclass(frozen=True)
class ReportEvalCase:
    """一条报告评测用例。

    expected_* 为 None 表示不约束；其余字段断言解析/归属结果。
    """

    id: str
    description: str
    report_text: str
    with_sales: bool = True
    with_price: bool = False
    record_statuses: tuple[str, ...] = ()
    expected_status: str | None = None
    expected_metrics: tuple[str, ...] = ()
    expected_metric_count: int | None = None
    inference_survives: bool | None = None
    limitation_contains: str | None = None


def _report(**overrides) -> str:
    payload = {
        "conclusion": "近 7 天销量为 3 件。",
        "metrics": [{"name": "total_units_sold", "value": "3", "unit": "units"}],
        "sections": [
            {
                "kind": "inference",
                "text": "销量偏低，需要检查流量。",
                "evidence_ids": [SALES_TOTAL_ID],
            }
        ],
    }
    payload.update(overrides)
    return json.dumps(payload, ensure_ascii=False)


def sales_message() -> ToolMessage:
    return ToolMessage(
        name="query_product_sales",
        tool_call_id="eval-sales",
        content=json.dumps(
            {
                "ok": True,
                "source": "sales.aggregate",
                "data": {
                    "product_id": SALES_PRODUCT_ID,
                    "date_from": "2026-12-01",
                    "date_to": "2026-12-07",
                    "days_in_range": 7,
                    "days_with_orders": 2,
                    "currency": "CNY",
                    "total_revenue": "28.00",
                    "total_units_sold": 3,
                    "order_count": 2,
                },
            }
        ),
    )


def price_message() -> ToolMessage:
    return ToolMessage(
        name="query_competitor_snapshots",
        tool_call_id="eval-price",
        content=json.dumps(
            {
                "ok": True,
                "source": "competitors.snapshots",
                "data": {
                    "items": [
                        {
                            "id": SNAPSHOT_ID,
                            "competitor_product_id": COMPETITOR_ID,
                            "price": "88.00",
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
        ),
    )


def run_report_case(case: ReportEvalCase, *, query: str = "评测问题") -> AnalysisReport | None:
    """确定性执行一条报告用例。"""
    parsed = parse_draft(case.report_text, query=query)
    if parsed.draft is None:
        return None
    messages = []
    if case.with_sales:
        messages.append(sales_message())
    if case.with_price:
        messages.append(price_message())
    records = [
        ToolCallRecord(tool="query_product_sales", status=status)
        for status in case.record_statuses
    ]
    return finalize_report(
        parsed.draft,
        messages,
        query=query,
        records=records,
        dropped=parsed.dropped,
    )


REPORT_CASES: tuple[ReportEvalCase, ...] = (
    ReportEvalCase(
        id="R01",
        description="干净报告：指标与推断都通过证据核对",
        report_text=_report(),
        expected_status="complete",
        expected_metrics=("total_units_sold",),
        inference_survives=True,
    ),
    ReportEvalCase(
        id="R02",
        description="中文指标名与单位别名归一化为规范值",
        report_text=_report(
            metrics=[
                {"name": "销售额", "value": "28.00", "unit": "元", "currency": "元"}
            ],
            sections=[],
        ),
        expected_status="complete",
        expected_metrics=("total_revenue",),
    ),
    ReportEvalCase(
        id="R03",
        description="带货币符号的数值被清洗后仍能核对",
        report_text=_report(
            metrics=[{"name": "total_revenue", "value": "¥28.00", "unit": "money", "currency": "CNY"}],
            sections=[],
        ),
        expected_status="complete",
        expected_metrics=("total_revenue",),
    ),
    ReportEvalCase(
        id="R04",
        description="未知证据引用的推断降级为限制段落",
        report_text=_report(
            sections=[{"kind": "inference", "text": "无来源推断", "evidence_ids": ["ev-1"]}]
        ),
        expected_status="partial",
        inference_survives=False,
        limitation_contains="推断",
    ),
    ReportEvalCase(
        id="R05",
        description="金额指标缺币种只丢该指标，不丢整份报告",
        report_text=_report(
            metrics=[{"name": "total_revenue", "value": "28.00", "unit": "money"}],
            sections=[],
        ),
        expected_status="partial",
        expected_metric_count=0,
        limitation_contains="指标",
    ),
    ReportEvalCase(
        id="R06",
        description="竞品价格指数不得冒充金额指标",
        report_text=_report(
            metrics=[
                {
                    "name": "competitor_price",
                    "value": "88.00",
                    "unit": "money",
                    "currency": "CNY",
                }
            ],
            sections=[],
        ),
        with_price=True,
        expected_status="partial",
        expected_metric_count=0,
        limitation_contains="指标",
    ),
    ReportEvalCase(
        id="R07",
        description="工具执行失败时状态降为 partial",
        report_text=_report(),
        record_statuses=("ok", "error"),
        expected_status="partial",
        expected_metrics=("total_units_sold",),
    ),
    ReportEvalCase(
        id="R08",
        description="没有任何工具证据时降为 degraded",
        report_text=_report(sections=[]),
        with_sales=False,
        expected_status="degraded",
        expected_metric_count=0,
        limitation_contains="证据",
    ),
    ReportEvalCase(
        id="R09",
        description="引用唯一指标名时可解析为证据 ID",
        report_text=_report(
            sections=[
                {"kind": "inference", "text": "销量偏低", "evidence_ids": ["total_units_sold"]}
            ]
        ),
        expected_status="complete",
        inference_survives=True,
    ),
    ReportEvalCase(
        id="R10",
        description="同名指标重复出现时合并为一条",
        report_text=_report(
            metrics=[
                {"name": "total_units_sold", "value": "3", "unit": "units"},
                {"name": "total_units_sold", "value": "3", "unit": "units"},
            ],
            sections=[],
        ),
        expected_status="complete",
        expected_metrics=("total_units_sold",),
        expected_metric_count=1,
    ),
    ReportEvalCase(
        id="R11",
        description="模型自报状态与证据包由服务端接管",
        report_text=json.dumps(
            {
                "query": "模型写错的问题",
                "status": "degraded",
                "conclusion": "近 7 天销量为 3 件。",
                "metrics": [{"name": "total_units_sold", "value": "3", "unit": "units"}],
                "sections": [],
                "evidence_bundle": {"items": []},
            },
            ensure_ascii=False,
        ),
        expected_status="complete",
        expected_metrics=("total_units_sold",),
    ),
)

CASES_BY_ID: dict[str, ReportEvalCase] = {case.id: case for case in REPORT_CASES}

assert len(REPORT_CASES) == 11, f"期望 11 条报告用例，实际 {len(REPORT_CASES)} 条"
assert len(CASES_BY_ID) == 11, "报告用例存在重复 ID"
