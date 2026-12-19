"""计划模式 SystemMessage 压缩与工具目录精简回归。"""

import uuid
from datetime import UTC, datetime

from pydantic import BaseModel

from app.domains.analysis.date_context import resolve_date_context
from app.domains.analysis.plan_schemas import (
    _PLAN_SYSTEM_PROMPT,
    AnalysisPlan,
    PlanStep,
    build_plan_system_prompt,
    build_replan_messages,
    build_session_target_block,
    build_tool_catalog,
)

NOW = datetime(2026, 12, 16, 10, tzinfo=UTC)


class _FakeTool:
    def __init__(self, name: str, description: str) -> None:
        self.name = name
        self.description = description
        self.args_schema = type(
            "A",
            (BaseModel,),
            {"__annotations__": {"sku": str}},
        )


def test_catalog_is_name_and_one_line_purpose() -> None:
    text = build_tool_catalog([_FakeTool("query_products", "查询商品列表\n更多说明")])
    assert "query_products" in text
    assert "查询商品列表" in text
    assert "更多说明" not in text
    assert "参数：" not in text
    assert "必填" not in text


def test_static_prompt_is_compressed_but_keeps_rules() -> None:
    assert len(_PLAN_SYSTEM_PROMPT) < 1000
    for keyword in ("{max_steps}", "tenant_id", "计算工具", "空结果"):
        assert keyword in _PLAN_SYSTEM_PROMPT


def test_static_prompt_precedes_date_and_target() -> None:
    context = resolve_date_context("最近一周", now=NOW)
    block = build_session_target_block(
        target_kind="product",
        target_id=uuid.UUID(int=1),
        target_name="商品A",
        available=True,
    )
    text = build_plan_system_prompt("CATALOG", date_context=context, target_block=block)
    static_end = text.index("## 可用工具")
    assert text.index("## 会话绑定对象") < static_end
    assert text.index("2026-12-10") < static_end
    assert "商品A" in text


def test_session_target_block_marks_unavailable() -> None:
    block = build_session_target_block(
        target_kind="competitor_product",
        target_id=uuid.UUID(int=1),
        target_name="竞品A",
        available=False,
    )
    assert "竞品A" in block
    assert "不再可用" in block
    assert "竞品商品" in block


def test_replan_accepts_target_block() -> None:
    context = resolve_date_context("最近一周", now=NOW)
    block = "## 会话绑定对象\nTARGET-BLOCK"
    messages = build_replan_messages(
        catalog="",
        query="最近一周",
        plan=AnalysisPlan(steps=[PlanStep(tool="query_products", args={})]),
        results_text="无数据",
        date_context=context,
        target_block=block,
    )
    assert "TARGET-BLOCK" in messages[0].content
    assert "2026-12-10" in messages[0].content
