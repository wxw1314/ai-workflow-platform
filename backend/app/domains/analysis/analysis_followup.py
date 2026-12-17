"""排名后诊断的受控续查：只使用本轮已授权结果中的商品及竞品 ID。"""

import json
import re
from collections.abc import Sequence

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

from app.domains.analysis.plan_schemas import AnalysisPlan, PlanStep

MAX_PLAN_REPLANS = 2  # 排名 → 商品诊断/关联比价 → 已关联竞品历史，最多三轮工具执行。


def current_turn_messages(messages: Sequence[BaseMessage]) -> list[BaseMessage]:
    for index in range(len(messages) - 1, -1, -1):
        if isinstance(messages[index], HumanMessage):
            return list(messages[index:])
    return list(messages)


def current_turn_tool_messages(messages: Sequence[BaseMessage]) -> list[ToolMessage]:
    return [m for m in current_turn_messages(messages) if isinstance(m, ToolMessage)]


def analysis_question(messages: Sequence[BaseMessage]) -> str:
    """用户只补充日期时延续原分析目标；日期窗口仍单独从最新用户输入解析。"""
    queries = [
        m.content
        for m in messages
        if isinstance(m, HumanMessage) and isinstance(m.content, str)
    ]
    if not queries:
        return ""
    query = queries[-1]
    business = r"商品|竞品|销量|销售|库存|促销|原因|分析|价格|排名"
    if re.search(business, query) or not re.search(
        r"最近|过去|近\s*\d|前|上周|本周|上月|本月|昨天|今天|\d{4}[-年/]", query
    ):
        return query
    for previous in reversed(queries[:-1]):
        if re.search(business, previous):
            return f"{previous}\n用户补充的时间条件：{query}"
    return query


def combined_plan(plans: list[dict]) -> AnalysisPlan:
    parsed = [AnalysisPlan.model_validate(plan) for plan in plans]
    return AnalysisPlan(
        intent=parsed[0].intent if parsed else "",
        steps=[step for plan in parsed for step in plan.steps],
    )


def normalize_rank_request(plan: AnalysisPlan, query: str) -> AnalysisPlan:
    """明确询问单个销量最差商品时，不能误用默认的销售额降序排名。"""
    if not re.search(r"销量.{0,8}(最差|最低|最少)", query):
        return plan
    steps = []
    for step in plan.steps:
        if step.tool == "rank_products_by_sales":
            args = {**step.args, "sort_by": "units", "sort_order": "asc"}
            if re.search(r"哪个|哪一个|哪款|最差的商品", query):
                args["limit"] = 1
            step = step.model_copy(update={"args": args})
        steps.append(step)
    return plan.model_copy(update={"steps": steps})


def _results(messages):
    calls = {
        call["id"]: call
        for message in current_turn_messages(messages)
        if isinstance(message, AIMessage)
        for call in message.tool_calls
    }
    results = []
    for message in current_turn_tool_messages(messages):
        try:
            payload = json.loads(message.content)
        except ValueError, TypeError:
            continue
        if isinstance(payload, dict):
            results.append(
                (
                    message.name,
                    calls.get(message.tool_call_id, {}).get("args", {}),
                    payload,
                )
            )
    return results


def followup_steps(query: str, messages: Sequence[BaseMessage]) -> list[PlanStep]:
    """有排名且用户要求继续诊断时生成缺少的受控步骤；失败查询算已尝试，不无限重试。"""
    wants_competitors = bool(re.search(r"竞品|竞争对手", query))
    wants_diagnosis = bool(re.search(r"原因|为什么|为何|诊断|分析", query))
    if not (wants_competitors or wants_diagnosis):
        return []
    results = _results(messages)
    ranked = [
        p
        for name, _, p in results
        if name == "rank_products_by_sales"
        and p.get("ok") is True
        and isinstance(p.get("data"), dict)
        and p["data"].get("items")
        and isinstance(p["data"]["items"], list)
        and isinstance(p["data"]["items"][0], dict)
    ]
    if not ranked:
        return []  # 没有销售记录就没有可选择的对象，不凭空补一个商品。
    pid = str(ranked[0]["data"]["items"][0].get("product_id") or "")
    if not pid:
        return []
    # 只把针对同一排名商品的查询视为已覆盖，店铺全部促销不能代替商品关联促销。
    attempted = {
        name for name, args, _ in results if str(args.get("product_id", "")) == pid
    }
    pending = []

    def require(tool, args, purpose):
        pending.append(PlanStep(tool=tool, args=args, purpose=purpose))

    if wants_competitors and "compare_competitor_prices" not in attempted:
        require(
            "compare_competitor_prices",
            {"product_id": pid},
            "查询该商品实际关联竞品及最新价差，不能把价差当作因果证明",
        )
    if wants_diagnosis:
        if not attempted.intersection({"query_product_sales", "compare_sales_periods"}):
            require(
                "query_product_sales",
                {"product_id": pid, "include_trend": True},
                "核对该商品在用户指定时间内的销量和销售趋势",
            )
        if "query_promotions" not in attempted:
            require(
                "query_promotions",
                {"product_id": pid},
                "通过商品促销关联查询同期活动背景，区分事实和可能影响",
            )
        if "query_inventory" not in attempted:
            require(
                "query_inventory",
                {"product_id": pid, "include_history": True},
                "核对该商品同期库存，缺失时明确说明",
            )
    if wants_competitors and wants_diagnosis:
        fetched = {
            str(args.get("competitor_product_id"))
            for name, args, _ in results
            if name == "query_competitor_snapshots"
        }
        for name, args, payload in results:
            if (
                name != "compare_competitor_prices"
                or str(args.get("product_id", "")) != pid
                or payload.get("ok") is not True
            ):
                continue
            data = payload.get("data")
            if not isinstance(data, dict):
                continue
            for item in data.get("items") or []:
                cpid = str(item.get("competitor_product_id") or "")
                if cpid and cpid not in fetched:
                    require(
                        "query_competitor_snapshots",
                        {"competitor_product_id": cpid, "status": "ok"},
                        "核对实际关联竞品在同一时间窗口的价格历史，不使用最新价格冒充历史价格",
                    )
                    fetched.add(cpid)
    return pending


def complete_followup_plan(
    proposed: AnalysisPlan, required: list[PlanStep], *, max_steps: int
) -> AnalysisPlan:
    """补齐模型漏掉的诊断步骤；有界执行，未覆盖部分交给后续轮次或限制说明。"""

    def key(step):
        return (
            step.tool,
            step.args.get("product_id"),
            step.args.get("competitor_product_id"),
        )

    required_keys = {key(step) for step in required}
    product_ids = {
        step.args["product_id"] for step in required if step.args.get("product_id")
    }
    competitor_ids = {
        step.args["competitor_product_id"]
        for step in required
        if step.args.get("competitor_product_id")
    }

    def in_scope(step):
        if not required:
            return True
        if step.args.get("product_id") and step.args["product_id"] not in product_ids:
            return False
        if (
            step.args.get("competitor_product_id")
            and step.args["competitor_product_id"] not in competitor_ids
        ):
            return False
        if step.tool == "query_promotions" and not step.args.get("product_id"):
            return False
        return True

    # 关键步骤使用服务端取得的对象ID；模型可补充其他只读检查，仍走原参数和权限校验。
    steps = [
        *required,
        *(
            step
            for step in proposed.steps
            if key(step) not in required_keys and in_scope(step)
        ),
    ]
    return proposed.model_copy(update={"steps": steps[:max_steps]})
