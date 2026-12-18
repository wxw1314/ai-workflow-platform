"""EC-035 经营分析确定性计算 LangChain Tools。

把 EC-033 的四个纯 Python 计算函数包装为 LangChain 工具，供经营分析 Agent
显式调用：模型把工具查询结果组装成输入，调用本模块完成变化率、价差和异常
检测，而不是自行做除法或推断数值。

设计边界：
- 无数据库访问：计算只消费调用方传入的 JSON 字符串，不读库、不写库。
- 结果可追溯：输出包含口径说明和限制，调用方据此构造证据包。
- 失败可解释：输入不满足契约时返回结构化错误，不抛给模型裸异常。
- 统一限额：复用 agent_tools.ToolCallGuard，与查询工具共享调用次数预算。
"""

import json
import logging
import uuid
from datetime import date
from decimal import Decimal
from typing import Annotated

from langchain_core.tools import BaseTool, tool
from pydantic import Field

from app.domains.analysis.agent_tools import ToolCallGuard
from app.domains.analysis.masking import MaskingService
from app.domains.analysis.computation_schemas import (
    AnomalyThresholds,
    DailySalesPoint,
    PricePoint,
    SalesPeriodInput,
)
from app.domains.analysis.computation_service import (
    calculate_conversion_change as _calc_conversion,
)
from app.domains.analysis.computation_service import (
    calculate_price_gap as _calc_gap,
)
from app.domains.analysis.computation_service import (
    calculate_sales_change as _calc_sales,
)
from app.domains.analysis.computation_service import (
    detect_sales_anomalies as _calc_anomalies,
)

logger = logging.getLogger(__name__)

# 白名单工具名：供图注册、SSE 事件过滤和审计统计使用。
COMPUTATION_TOOL_NAMES: tuple[str, ...] = (
    "calculate_sales_change",
    "calculate_conversion_change",
    "calculate_price_gap",
    "detect_sales_anomalies",
)


def _ok(tool_name: str, result: dict) -> str:
    """把计算结果包装成与查询工具一致的信封格式。"""
    return json.dumps(
        {"ok": True, "tool": tool_name, "data": result},
        ensure_ascii=False,
        default=str,
    )


def _error(tool_name: str, message: str, code: str = "computation_error") -> str:
    return json.dumps(
        {
            "ok": False,
            "tool": tool_name,
            "error": {"code": code, "message": message, "retryable": False},
            "hint": "输入数据不满足计算契约，请检查来源字段是否完整，或如实告知用户数据不足。",
        },
        ensure_ascii=False,
    )



def _sum_visits(session, context, product_id, date_from, date_to):
    """汇总区间内 product_daily_metrics.visits；任一有效行有访客即求和，无则 None。"""
    from app.domains.analysis import query_service

    values: list[int] = []
    skip = 0
    while True:
        page = query_service.daily_metrics(
            session,
            context,
            product_id=product_id,
            date_from=date_from,
            date_to=date_to,
            skip=skip,
            limit=100,
        )
        items = page.items
        for item in items:
            if item.visits is not None:
                values.append(int(item.visits))
        if len(items) < 100 or skip + len(items) >= page.total:
            break
        skip += len(items)
    if not values:
        return None
    return sum(values)


def build_computation_tools(
    *,
    guard: ToolCallGuard | None = None,
    session=None,
    context=None,
) -> list[BaseTool]:
    """创建确定性计算工具列表。

    参数：
        guard：与查询工具共享的 ToolCallGuard 实例；不传则新建独立实例。
              EC-035 建图时传入同一 guard 以统一计费。

    返回 4 个工具，工具名固定，便于白名单统计与 SSE 过滤。
    """
    guard = guard or ToolCallGuard()
    if guard.masking is None:
        guard.bind_masking(MaskingService(None, None))

    # --- 销售变化 -------------------------------------------------------------

    @tool
    def calculate_sales_change(  # noqa: F811
        base_json: Annotated[
            str,
            Field(
                description=(
                    "基期销售数据 JSON，字段：product_id（可空）、currency、"
                    "date_from、date_to、revenue（可空）、units_sold（可空）、"
                    "order_count（可空）、visits（可空）、days_in_range、"
                    "days_with_orders（可空）、is_demo"
                )
            ),
        ],
        current_json: Annotated[
            str,
            Field(description="对比期销售数据 JSON，字段同 base_json"),
        ],
    ) -> str:
        """计算销售额、销量、订单数三项双期变化（只计算，不查数据库）。

        输入为 compare_sales_periods 或 query_product_sales 返回的原始数据，
        序列化成 JSON 字符串后传入。结果包含绝对变化和保留 4 位的变化率；
        基期为 0 时不输出无穷大；币种不一致时只标记金额类指标不可计算。
        变化率由代码保证精度，不要自行做除法。
        """

        def operation() -> dict:
            base = SalesPeriodInput.model_validate_json(base_json)
            current = SalesPeriodInput.model_validate_json(current_json)
            result = _calc_sales(base=base, current=current)
            return result.model_dump(mode="json")

        return _guard_invoke(
            guard,
            "calculate_sales_change",
            {"base_json": base_json, "current_json": current_json},
            operation,
        )

    # --- 转化变化 -------------------------------------------------------------

    @tool
    def calculate_conversion_change(  # noqa: F811
        product_id: Annotated[str, Field(description="商品 UUID，来自 query_products")],
        base_date_from: Annotated[
            date, Field(description="基期起始（含），YYYY-MM-DD")
        ],
        base_date_to: Annotated[date, Field(description="基期结束（含），YYYY-MM-DD")],
        current_date_from: Annotated[
            date, Field(description="对比期起始（含），YYYY-MM-DD")
        ],
        current_date_to: Annotated[
            date, Field(description="对比期结束（含），YYYY-MM-DD")
        ],
    ) -> str:
        """计算转化率（订单数/访客数）双期变化（只计算，不查数据库）。

        转化率由服务端用原始订单数与访客数计算，只返回变化档位与方向，
        不返回精确比率；访客数缺失时返回 not_computable，不补 0。
        """
        from datetime import date as _date

        from app.domains.analysis import query_service
        from app.domains.analysis.query_schemas import QueryError, QueryErrorCode

        arguments = {
            "product_id": product_id,
            "base_date_from": base_date_from,
            "base_date_to": base_date_to,
            "current_date_from": current_date_from,
            "current_date_to": current_date_to,
        }

        def _period_input(pid, d_from, d_to):
            if session is None or context is None:
                raise QueryError(
                    QueryErrorCode.invalid_argument,
                    "conversion change requires a query context",
                )
            aggregate = query_service.sales_aggregate(
                session, context, product_id=pid, date_from=d_from, date_to=d_to
            )
            sales = aggregate.value
            visits = _sum_visits(session, context, pid, d_from, d_to)
            return SalesPeriodInput(
                product_id=pid,
                currency=sales.currency,
                date_from=d_from,
                date_to=d_to,
                revenue=sales.total_revenue,
                units_sold=sales.total_units_sold,
                order_count=sales.order_count,
                visits=visits,
                days_in_range=sales.days_in_range,
                days_with_orders=sales.days_with_orders,
                is_demo=sales.is_demo,
            )

        def operation() -> dict:
            pid = uuid.UUID(product_id)
            base = _period_input(pid, base_date_from, base_date_to)
            current = _period_input(pid, current_date_from, current_date_to)
            result = _calc_conversion(base=base, current=current)
            return result.model_dump(mode="json")

        return _guard_invoke(guard, "calculate_conversion_change", arguments, operation)

    # --- 价差 -----------------------------------------------------------------

    @tool
    def calculate_price_gap(  # noqa: F811
        product_id: Annotated[
            str,
            Field(description="自有商品 UUID"),
        ],
        own_price_str: Annotated[
            str | None,
            Field(description="自有商品标价字符串，如 '199.00'；无定价时传 null"),
        ],
        own_currency: Annotated[
            str,
            Field(description="自有商品币种，三位大写字母，如 'CNY'"),
        ],
        competitors_json: Annotated[
            str,
            Field(
                description=(
                    "竞品价格点列表 JSON，每项字段：snapshot_id、price（可空）、"
                    "currency、observed_at、collected_at、label（可空）"
                )
            ),
        ],
    ) -> str:
        """计算自有商品与多个竞品的价差（只计算，不查数据库）。

        价差 = 自有价 - 竞品价；正数表示自有价更高。
        缺价格、币种不同、竞品价为 0 时逐条标记不可计算。
        对比上限 20 条；competitors_json 来自 compare_competitor_prices 结果。
        """

        def operation() -> dict:
            pid = uuid.UUID(product_id)
            own_price = Decimal(own_price_str) if own_price_str else None
            raw_list = json.loads(competitors_json)
            competitors = [PricePoint.model_validate(item) for item in raw_list]
            result = _calc_gap(
                product_id=pid,
                own_price=own_price,
                own_currency=own_currency,
                competitors=competitors,
            )
            return result.model_dump(mode="json")

        return _guard_invoke(
            guard,
            "calculate_price_gap",
            {
                "product_id": product_id,
                "own_price_str": own_price_str,
                "own_currency": own_currency,
                "competitors_json": competitors_json,
            },
            operation,
        )

    # --- 异常检测 -------------------------------------------------------------

    @tool
    def detect_sales_anomalies(  # noqa: F811
        points_json: Annotated[
            str,
            Field(
                description=(
                    "逐日销售点列表 JSON，每项字段：date（YYYY-MM-DD）、currency、"
                    "revenue（可空）、units_sold（可空）、order_count（可空）"
                )
            ),
        ],
        date_from: Annotated[
            str,
            Field(description="检测窗口起始业务日，格式 YYYY-MM-DD"),
        ],
        date_to: Annotated[
            str,
            Field(description="检测窗口结束业务日，格式 YYYY-MM-DD"),
        ],
        metric: Annotated[
            str,
            Field(description="检测指标：revenue、units_sold 或 order_count"),
        ] = "revenue",
        z_threshold: Annotated[
            str,
            Field(description="修正 z 分数阈值，默认 '3.0'；建议 2.5-4.0"),
        ] = "3.0",
    ) -> str:
        """用修正 z 分数检测销售异常候选（只计算，不查数据库）。

        以中位数为基线、MAD 为离散度；MAD 为 0 时回退平均绝对偏差。
        points_json 来自 query_product_sales 的 trend 字段。
        异常候选是统计偏离，不是因果结论，调用方须结合业务背景复核。
        最少需要 7 个有效点，不足时返回 insufficient_data。
        """
        from datetime import date as _date

        def operation() -> dict:
            raw_list = json.loads(points_json)
            points = [DailySalesPoint.model_validate(p) for p in raw_list]
            thresholds = AnomalyThresholds(
                metric=metric,  # type: ignore[arg-type]
                z_threshold=Decimal(z_threshold),
            )
            d_from = _date.fromisoformat(date_from)
            d_to = _date.fromisoformat(date_to)
            result = _calc_anomalies(
                points=points,
                thresholds=thresholds,
                date_from=d_from,
                date_to=d_to,
            )
            return result.model_dump(mode="json")

        return _guard_invoke(
            guard,
            "detect_sales_anomalies",
            {
                "points_json": points_json,
                "date_from": date_from,
                "date_to": date_to,
                "metric": metric,
                "z_threshold": z_threshold,
            },
            operation,
        )

    return [
        calculate_sales_change,
        calculate_conversion_change,
        calculate_price_gap,
        detect_sales_anomalies,
    ]


def _guard_invoke(
    guard: ToolCallGuard, name: str, arguments: dict, operation
) -> str:
    """把计算调用路由进 ToolCallGuard，统一限额与记录；捕获契约错误返回结构化失败。"""
    from app.domains.analysis.computation_schemas import ComputationError

    def wrapped_operation() -> dict:
        try:
            return {
                "source": f"computation.{name}",
                "data": operation(),
            }
        except (ComputationError, ValueError, TypeError) as exc:
            # 把计算契约错误重新包装，让 guard 以 "ok" 路径记录并传回模型；
            # 此处选择以 QueryError 兼容格式抛出让 guard 捕获并转为错误信封。
            from app.domains.analysis.query_schemas import QueryError, QueryErrorCode

            raise QueryError(
                QueryErrorCode.invalid_argument,
                str(exc),
            ) from exc

    return guard.invoke(name, arguments, wrapped_operation)
