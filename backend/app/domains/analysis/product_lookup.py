"""商品精确定位的规划约束；查详情即可结束，SKU 有歧义时先确认对象。"""

import json
import re
from collections.abc import Sequence
from uuid import UUID

from langchain_core.messages import BaseMessage

from app.domains.analysis.plan_schemas import (
    AnalysisPlan,
    trailing_tool_messages,
)

_UUID = re.compile(
    r"(?<![\da-f])([\da-f]{8}-[\da-f]{4}-[\da-f]{4}-[\da-f]{4}-[\da-f]{12})(?![\da-f])",
    re.IGNORECASE,
)


def normalize_product_lookup(plan: AnalysisPlan, query: str) -> AnalysisPlan:
    """唯一明确 UUID 原样用于精确查询，纠正模型猜页码或漏传 ID 的计划。"""
    ids = {
        str(UUID(match.group(1)))
        for match in _UUID.finditer(query)
        # SKU 本身也可能长得像 UUID；用户明确标成 SKU 时不能换成主键条件。
        if not re.search(
            r"sku\s*(?:为|是)?\s*[:：=]?\s*[\"'`“]?\s*$",
            query[: match.start()],
            re.IGNORECASE,
        )
    }
    product_id = next(iter(ids)) if len(ids) == 1 else None
    steps = []
    for step in plan.steps:
        if step.tool == "query_products":
            args = dict(step.args)
            if product_id:
                args.update(product_id=product_id, skip=0, limit=1)
            elif (
                args.get("product_id") is not None
                or args.get("sku") is not None
                or args.get("title") is not None
            ):
                # 精确筛选从首个匹配项开始，不能继承全量列表的猜测偏移。
                args["skip"] = 0
            step = step.model_copy(update={"args": args})
        steps.append(step)
    return plan.model_copy(update={"steps": steps})


def product_lookup_is_terminal(
    plan: AnalysisPlan,
    query: str,
    messages: Sequence[BaseMessage],
) -> bool:
    """精确详情查询不反复发现；跨平台 SKU 多候选时禁止任意选中后继续分析。"""
    if not plan.steps or any(
        step.tool != "query_products"
        or not (
            step.args.get("product_id")
            or step.args.get("sku")
            or step.args.get("title")
        )
        for step in plan.steps
    ):
        return False
    results = trailing_tool_messages(messages)
    if len(results) != len(plan.steps):
        return False
    for step, message in zip(plan.steps, results, strict=True):
        try:
            payload = json.loads(message.content)
        except TypeError, ValueError:
            return False
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            return False
        data = payload.get("data")
        if not isinstance(data, dict):
            return False
        if (
            (step.args.get("sku") or step.args.get("title"))
            and not step.args.get("product_id")
            and data.get("total", 0) > 1
        ):
            # SKU 或名称子串匹配到多个候选时必须先确认，不能任意选一个继续分析。
            return True
    # 销量等问题还需要把真实 ID 交给下一轮；仅询问商品信息则直接成文。
    return not re.search(
        r"销售|销量|卖了|订单|营收|收入|趋势|竞品|竞争|库存|缺货|促销|转化|利润|毛利|改进|改善|建议|原因|表现",
        query,
    )
