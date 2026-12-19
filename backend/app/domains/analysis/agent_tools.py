"""EC-032 经营分析只读 LangChain Tools。

把 EC-031 只读查询门面注册为 8 个白名单工具，供 Agent 动态选择：
query_products、query_product_sales、compare_sales_periods、query_inventory、
query_promotions、query_competitors、query_competitor_snapshots、
compare_competitor_prices。

设计边界：
- 只读：工具只委托 query_service 的只读门面，不提交事务、不写库、不生成 SQL/Shell/Python。
- 身份不可伪造：owner 来自服务端构造的 QueryContext，工具参数里没有 user_id / tenant_id。
- 结果有界：单次返回条数、单条结果字符数、工具调用次数和累计时长都有硬上限。
- 失败可解释：异常统一转成结构化 JSON 错误码，模型据此调整参数或如实说明数据不足。
- 可观测：每次调用都会写入 ToolCallRecord 和结构化日志，供后续 SSE/审计消费。
"""

import copy
import json
import logging
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from langchain_core.tools import BaseTool, tool
from pydantic import Field
from sqlmodel import Session

from app.domains.analysis import query_service
from app.domains.analysis.masking import MaskingService
from app.domains.analysis.masking_policy import SKU_ALIAS_PATTERN
from app.domains.analysis.query_schemas import (
    QueryContext,
    QueryError,
    QueryErrorCode,
    QueryPage,
    QueryValue,
    SessionTarget,
)
from app.domains.analysis.report_evidence import evidence_ids_for_tool
from app.models_ecommerce import (
    Platform,
    ProductStatus,
    PromotionStatus,
    SnapshotStatus,
)

logger = logging.getLogger(__name__)

# --- 工具级硬上限 -----------------------------------------------------------
# 单次分析会话（一次 Agent 运行）最多允许的工具调用次数，包含重复调用。
MAX_TOOL_CALLS_PER_RUN = 24
# 单次分析会话工具累计执行时长预算（秒）；超时后拒绝继续查询，避免整轮分析被拖死。
MAX_TOOL_SECONDS_PER_RUN = 30.0
# 单个工具结果序列化后进入模型上下文的最大字符数；超出时按条目截断并显式标注。
MAX_TOOL_RESULT_CHARS = 12_000
# 工具默认比 API 更保守：默认 10 条、最多 20 条，控制 Token 成本。
DEFAULT_TOOL_LIMIT = 10
MAX_TOOL_LIMIT = 20
# 趋势点超过该天数时不返回逐日明细，提示模型缩小范围，避免一次输出数百个点。
MAX_TOOL_TREND_DAYS = 62

# 错误码 → 是否允许模型修改参数后重试；数据库不可用可稍后重试，但不得解释为“没有数据”。
_RETRYABLE_CODES = frozenset(
    {
        QueryErrorCode.invalid_range,
        QueryErrorCode.invalid_argument,
        QueryErrorCode.result_too_large,
        QueryErrorCode.database_unavailable,
    }
)

# 错误码 → 给模型的下一步动作提示；提示只描述可做什么，不暴露内部实现或 SQL。
_ERROR_HINTS: dict[str, str] = {
    QueryErrorCode.not_found.value: (
        "对象不存在或不属于当前账号。请先用 query_products / query_competitors "
        "确认正确的 ID，不要猜测或复用其他账号的 ID。"
    ),
    QueryErrorCode.invalid_range.value: (
        "时间范围不合法：请检查起止顺序，单次跨度不得超过 366 天；UTC 时间必须带时区。"
    ),
    QueryErrorCode.invalid_argument.value: "参数不合法：请按工具说明修正参数后重试。",
    QueryErrorCode.result_too_large.value: (
        "结果规模超过上限：请缩小时间范围、分页读取或减少对比对象。"
    ),
    QueryErrorCode.database_unavailable.value: (
        "数据服务暂时不可用：不要把它解释为没有数据或 0，可稍后重试一次，"
        "仍失败时如实告知用户数据暂时无法读取。"
    ),
    QueryErrorCode.session_target_mismatch.value: (
        "本会话已绑定固定分析对象，只能查询该对象；需要分析其他对象或全店数据时，"
        "请提示用户新建一个不绑定对象的分析会话。"
    ),
    "internal_error": ("工具执行失败：不要编造结果，请如实告知用户本次查询失败。"),
}


@dataclass(slots=True)
class ToolCallRecord:
    """一次工具调用的可观测记录，供 SSE 事件、审计和测试断言使用。

    result 字段存储脱敏后的 JSON 字符串（LLM 看到的内容）；
    raw_data 字段存储脱敏前的原始 data 子树（前端数据展示用）。
    """

    tool: str
    status: str  # ok / error / repeated / rejected
    code: str | None = None
    duration_ms: int = 0
    result_chars: int = 0
    result: str = ""  # 脱敏后的完整 JSON 字符串
    raw_data: dict[str, Any] | None = None  # 脱敏前的原始 data 子树（仅 status=ok 时有值）
    raw_payload: dict[str, Any] | None = None  # 裁剪后、脱敏前的完整 payload（含 source/period）
    arguments: dict[str, Any] = field(default_factory=dict)
    # 记录本次调用后累计消耗的工具执行时长，便于排查 time_budget 拒绝。
    budget_seconds: float = 0.0


def _dumps(payload: Any) -> str:
    """统一 JSON 序列化：保留中文、Decimal/UUID/日期转字符串，便于模型阅读。"""
    return json.dumps(payload, ensure_ascii=False, default=str)


def _error_payload(tool_name: str, code: str, message: str) -> dict[str, Any]:
    """构造结构化错误：只给模型可执行的错误码、说明和下一步提示。"""
    return {
        "ok": False,
        "tool": tool_name,
        "error": {
            "code": code,
            "message": message,
            "retryable": code in {c.value for c in _RETRYABLE_CODES},
        },
        "hint": _ERROR_HINTS.get(code, _ERROR_HINTS["internal_error"]),
    }


def _find_item_lists(node: Any) -> list[dict[str, Any]]:
    """递归收集带 items 列表的字典，用于结果超长时按条目裁剪。"""
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        if isinstance(node.get("items"), list):
            found.append(node)
        for value in node.values():
            found.extend(_find_item_lists(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(_find_item_lists(value))
    return found


def _fit_payload(payload: dict[str, Any], max_chars: int) -> dict[str, Any]:
    """在字符上限内裁剪最大的 items 列表并标注截断，返回可序列化的 payload。

    裁剪只影响列表条目，不改变 total、source、period 等元数据，
    因此模型仍能看到真实总量并主动分页。证据 ID 必须在裁剪之后推导，
    避免模型引用已经被裁掉的条目。
    """
    if len(_dumps(payload)) <= max_chars:
        return payload

    trimmed = copy.deepcopy(payload)
    note = "结果超过长度上限，已按条目截断；请缩小时间范围或分页后重新查询。"
    marked = False

    # 每轮砍掉最大列表的一半，保证一定收敛（单元素列表会被整条移除）。
    for _ in range(32):
        candidates = _find_item_lists(trimmed.get("data"))
        if not candidates:
            break
        holder = max(candidates, key=lambda item: len(item["items"]))
        if not holder["items"]:
            break
        keep = len(holder["items"]) // 2
        del holder["items"][keep:]
        holder["truncated"] = True
        if not marked:
            trimmed.setdefault("notes", [])
            trimmed["notes"].append(note)
            marked = True
        if len(_dumps(trimmed)) <= max_chars:
            return trimmed

    # 无法通过裁剪列表降下来时，返回明确的超限错误，而不是把半截 JSON 交给模型。
    return _error_payload(
        str(payload.get("tool", "unknown")),
        QueryErrorCode.result_too_large.value,
        "result exceeds the output limit and cannot be truncated safely",
    )


def _call_key(tool_name: str, arguments: Mapping[str, Any]) -> str:
    """生成重复调用判定键：工具名 + 规范化参数。"""
    return f"{tool_name}:{_dumps(dict(arguments))}"


# 只接受自有商品 product_id 的商品专属工具；绑定竞品商品的会话一律拒绝。
_TARGET_PRODUCT_ONLY_TOOLS = frozenset(
    {
        "query_product_sales",
        "compare_sales_periods",
        "query_inventory",
        "query_refund_rate",
        "query_margin_cushion",
    }
)


def _same_target_id(value: Any, target_id: uuid.UUID) -> bool:
    """判断模型传入的对象 ID 是否等于会话绑定对象；非法 UUID 视为不匹配。"""
    if value is None:
        return False
    try:
        return uuid.UUID(str(value)) == target_id
    except (TypeError, ValueError):
        return False


def _check_product_target(
    tool_name: str, arguments: Mapping[str, Any], target: SessionTarget
) -> str | None:
    """绑定自有商品时的越界检查；返回拒绝原因，放行时返回 None。"""
    if tool_name == "rank_products_by_sales":
        return "会话已绑定单个自有商品，不能执行全店销售排名；请提示用户新建不绑定对象的会话。"
    if tool_name == "query_products":
        product_id = arguments.get("product_id")
        if product_id is not None:
            if not _same_target_id(product_id, target.id):
                return "只能查询会话绑定的商品，不能查询其他商品。"
            return None
        if not arguments.get("sku") and not arguments.get("title"):
            return "会话已绑定单个商品，不能用 query_products 列出全店商品；请传 product_id 查询绑定商品。"
        return None
    if tool_name in {"query_competitors", "query_competitor_snapshots"}:
        return "会话已绑定单个自有商品，不能查询竞品列表或其他对象；请提示用户新建不绑定对象的会话。"
    if tool_name == "compare_competitor_prices":
        if arguments.get("competitor_product_id") is not None:
            return "会话已绑定单个自有商品，只能按 product_id 查询该商品关联竞品价差。"
        if not _same_target_id(arguments.get("product_id"), target.id):
            return "只能查询会话绑定的商品。"
        return None
    if tool_name in _TARGET_PRODUCT_ONLY_TOOLS or tool_name == "query_promotions":
        if not _same_target_id(arguments.get("product_id"), target.id):
            return "只能查询会话绑定的商品，请改用该商品 ID。"
        return None
    return None


def _check_competitor_target(
    tool_name: str, arguments: Mapping[str, Any], target: SessionTarget
) -> str | None:
    """绑定竞品商品时的越界检查；返回拒绝原因，放行时返回 None。"""
    if tool_name == "rank_products_by_sales":
        return "会话已绑定单个竞品商品，不能执行全店销售排名；请提示用户新建不绑定对象的会话。"
    if (
        tool_name in {"query_products", "query_promotions"}
        or tool_name in _TARGET_PRODUCT_ONLY_TOOLS
    ):
        return "会话已绑定竞品商品，不能查询自有商品数据；请提示用户新建不绑定对象的会话。"
    if tool_name == "query_competitors":
        if arguments.get("competitor_id") is None:
            return "会话已绑定单个竞品商品，不能列出全部竞品；请传 competitor_id 查询所属竞品下的竞品商品。"
        return None
    if tool_name == "query_competitor_snapshots":
        if not _same_target_id(arguments.get("competitor_product_id"), target.id):
            return "只能查询会话绑定的竞品商品。"
        return None
    if tool_name == "compare_competitor_prices":
        if arguments.get("product_id") is not None:
            return "会话已绑定单个竞品商品，只能按 competitor_product_id 查询该竞品价格变化。"
        if not _same_target_id(arguments.get("competitor_product_id"), target.id):
            return "只能查询会话绑定的竞品商品。"
        return None
    return None


class ToolCallGuard:
    """单次分析会话内的工具限流、去重、计时和错误收口。

    由调用方（EC-035 的图）每次分析创建一个实例并传入 build_analysis_tools，
    从而在多个工具之间共享调用次数和时间预算。
    """

    def __init__(
        self,
        *,
        max_calls: int = MAX_TOOL_CALLS_PER_RUN,
        max_seconds: float = MAX_TOOL_SECONDS_PER_RUN,
        max_result_chars: int = MAX_TOOL_RESULT_CHARS,
        clock: Callable[[], float] = time.monotonic,
        masking: Any | None = None,
        target: SessionTarget | None = None,
    ) -> None:
        self.max_calls = max_calls
        self.max_seconds = max_seconds
        self.max_result_chars = max_result_chars
        self._clock = clock
        self._started = clock()
        self._target = target
        # 只累计工具实际执行耗时，不包含两次调用之间的模型推理空闲时间。
        self._executed_seconds = 0.0
        self._cache: dict[str, str] = {}
        self._repeats: dict[str, int] = {}
        self.records: list[ToolCallRecord] = []
        # SQLAlchemy Session 不支持同一会话的并发操作。模型一轮里并行调用多个
        # 工具时 ToolNode 会并发执行，这里用可重入锁把所有工具串行化。
        self._lock = threading.RLock()
        self.after_call: Callable[[], None] | None = None
        self._masking = masking

    def bind_masking(self, masking: Any) -> None:
        """绑定单轮分析的脱敏服务；重复调用时保留已绑定的实例。"""
        if self._masking is None:
            self._masking = masking

    @property
    def masking(self) -> Any | None:
        return self._masking

    @property
    def target(self) -> SessionTarget | None:
        return self._target

    @property
    def reveals(self) -> list[Any]:
        """本轮工具调用累计收集的揭示表条目。"""
        return list(self._masking.reveals) if self._masking is not None else []

    @property
    def call_count(self) -> int:
        return len(self.records)

    @property
    def executed_seconds(self) -> float:
        """工具累计执行时长（秒），不含模型推理等待时间。"""
        return self._executed_seconds

    @property
    def elapsed_seconds(self) -> float:
        """从守卫创建至今的墙钟时间，仅用于观测日志，不参与预算。"""
        return self._clock() - self._started

    def _check_target(
        self, tool_name: str, arguments: Mapping[str, Any]
    ) -> str | None:
        """检查工具调用是否超出会话绑定对象范围；越界时返回原因，否则 None。"""
        target = self._target
        if target is None:
            return None
        if target.kind == "product":
            return _check_product_target(tool_name, arguments, target)
        if target.kind == "competitor_product":
            return _check_competitor_target(tool_name, arguments, target)
        return None

    def _reject(
        self,
        tool_name: str,
        arguments: Mapping[str, Any],
        code: str,
        message: str,
    ) -> str:
        """拒绝执行并记录；拒绝同样计入调用次数，防止绕过预算。"""
        payload = _error_payload(tool_name, code, message)
        text = _dumps(payload)
        self.records.append(
            ToolCallRecord(
                tool=tool_name,
                status="rejected",
                code=code,
                result_chars=len(text),
                arguments=dict(arguments),
                budget_seconds=self.executed_seconds,
            )
        )
        logger.warning(
            "analysis_tool_rejected tool=%s code=%s calls=%s",
            tool_name,
            code,
            self.call_count,
        )
        return text

    def invoke(
        self,
        tool_name: str,
        arguments: Mapping[str, Any],
        operation: Callable[[], dict[str, Any]],
    ) -> str:
        """串行执行一次工具调用，保证同一 Session 不被并发访问。

        LangGraph 的 ToolNode 会并发执行同一轮里的多个 tool_call；这些工具
        共享同一个同步 Session，必须在这里排队，否则 SQLAlchemy 会抛
        "concurrent operations are not permitted"。
        """
        with self._lock:
            try:
                return self._invoke(tool_name, arguments, operation)
            finally:
                if self.after_call is not None:
                    self.after_call()

    def _invoke(
        self,
        tool_name: str,
        arguments: Mapping[str, Any],
        operation: Callable[[], dict[str, Any]],
    ) -> str:
        """执行一次工具调用，统一处理限流、去重、异常映射、序列化和记录。"""
        # 1) 调用次数与累计时长预算：超限直接拒绝，不再访问数据库。
        if len(self.records) >= self.max_calls:
            return self._reject(
                tool_name,
                arguments,
                "tool_call_limit",
                f"已达到本次分析的工具调用上限（{self.max_calls} 次），"
                "请基于已有结果总结，不要继续调用工具。",
            )
        if self.executed_seconds > self.max_seconds:
            return self._reject(
                tool_name,
                arguments,
                "tool_time_budget",
                f"本次分析的工具累计执行时长已超过 {self.max_seconds:.0f} 秒"
                f"（实际 {self.executed_seconds:.1f} 秒），"
                "请基于已有结果总结，不要继续调用工具。",
            )

        # 绑定对象的会话在这里拦截越界调用，避免执行不必要的数据库查询。
        mismatch = self._check_target(tool_name, arguments)
        if mismatch is not None:
            return self._reject(
                tool_name,
                arguments,
                QueryErrorCode.session_target_mismatch.value,
                mismatch,
            )

        key = _call_key(tool_name, arguments)

        # 2) 相同参数重复调用：复用上次结果，避免重复读库和重复消耗 Token。
        cached = self._cache.get(key)
        if cached is not None:
            self._repeats[key] = self._repeats.get(key, 1) + 1
            self.records.append(
                ToolCallRecord(
                    tool=tool_name,
                    status="repeated",
                    code="repeated_call",
                    result_chars=len(cached),
                    arguments=dict(arguments),
                    budget_seconds=self.executed_seconds,
                )
            )
            logger.info(
                "analysis_tool_call tool=%s status=repeated count=%s",
                tool_name,
                self._repeats[key],
            )
            payload = json.loads(cached)
            payload["repeat"] = {
                "count": self._repeats[key],
                "note": "相同参数的重复调用：已返回上次结果，未再次读取数据库。",
            }
            return _dumps(payload)

        # 3) 执行；QueryError 映射为业务错误，其他异常只记录日志，不向模型泄露细节。
        started = self._clock()
        try:
            payload = operation()
            status, code = "ok", None
        except QueryError as exc:
            payload = _error_payload(tool_name, exc.code.value, exc.message)
            status, code = "error", exc.code.value
        except Exception:  # noqa: BLE001 - 工具边界必须收口所有异常
            logger.exception("analysis_tool_failed tool=%s", tool_name)
            payload = _error_payload(
                tool_name,
                "internal_error",
                "tool execution failed",
            )
            status, code = "error", "internal_error"

        duration_ms = int((self._clock() - started) * 1000)
        # 只把本次工具实际执行耗时计入预算；重复调用和拒绝不累加。
        self._executed_seconds += duration_ms / 1000.0

        if status == "ok":
            # 在脱敏前保留原始 data 子树，供前端数据展示使用。
            raw_data = copy.deepcopy(payload.get("data"))
            # 先在长度上限内裁剪，再推导证据 ID：模型只会看到仍然存在的条目，
            # 复制的 ID 也一定能在报告证据包中找回。
            fitted = _fit_payload(payload, self.max_result_chars)
            raw_payload = copy.deepcopy(fitted)
            if fitted.get("ok") is False:
                # 无法安全裁剪：返回结构化超限错误，不附证据 ID。
                text = _dumps(fitted)
            else:
                if self._masking is not None:
                    masked = self._masking.mask_payload(tool_name, fitted)
                else:
                    masked = _mask_for_llm(fitted)
                envelope: dict[str, Any] = {
                    "ok": True,
                    "tool": tool_name,
                    **masked,
                    "duration_ms": duration_ms,
                }
                evidence_ids = evidence_ids_for_tool(tool_name, fitted)
                if evidence_ids:
                    envelope["evidence_ids"] = evidence_ids
                text = _dumps(envelope)
        else:
            raw_data = None
            raw_payload = None
            text = _dumps(payload)

        self.records.append(
            ToolCallRecord(
                tool=tool_name,
                status=status,
                code=code,
                duration_ms=duration_ms,
                result_chars=len(text),
                result=text,
                raw_data=raw_data,
                raw_payload=raw_payload,
                arguments=dict(arguments),
                budget_seconds=self.executed_seconds,
            )
        )
        if status == "ok":
            self._cache[key] = text

        logger.info(
            "analysis_tool_call tool=%s status=%s code=%s duration_ms=%s chars=%s",
            tool_name,
            status,
            code,
            duration_ms,
            len(text),
        )
        return text


def _parse_uuid(value: str, field_name: str) -> uuid.UUID:
    """解析模型传入的 UUID；非法格式按参数错误返回，而不是抛给上层。"""
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise QueryError(
            QueryErrorCode.invalid_argument,
            f"{field_name} is not a valid UUID",
        ) from exc


def _dump_model(obj: Any) -> Any:
    """把 Pydantic 模型或普通值转为可 JSON 序列化的结构（Decimal 保留字符串精度）。"""
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    return obj


# --------------------------------------------------------------------------
# LLM 输出脱敏
#
# 目的：不把绝对价格直接喂给模型。
# - 价格类字段 → 价格指数（基数 88）：index = price ÷ 88 × 100，保留 2 位
#
# 销售聚合值（销售额、销量、订单数）按业务需要给模型真值：
# 报告指标核对与证据构建依赖精确数值，区间串会导致证据校验失败。
# 价格证据在报告层以 price_index 单位如实标注，不冒充金额。
# 只影响 Agent 工具层的序列化输出，不改任何业务查询逻辑或前端 API。
# --------------------------------------------------------------------------

# 需要转为价格指数的字段名（绝对金额，不适合让模型直接看到原值）
_PRICE_KEYS = frozenset({
    "list_price", "price", "unit_price", "unit_cost",
    "own_price", "gap_amount", "absolute_change",
    "candidate_price", "total_fees", "gross_profit",
})

# 价格指数基数：88 元对应指数 100
_PRICE_BASE = Decimal("88")


def _to_price_index(value: Any) -> str:
    """把绝对价格换算为价格指数（基数 88 → 指数 100），保留 2 位小数。

    例：88 元 → 100.00，99 元 → 112.50，66 元 → 75.00。
    模型得到的是相对比例，而不是可以推算运营成本的原始金额。
    value 为 None 或无法换算时返回 None，不能补 0 冒充空值。
    """
    if value is None:
        return None
    try:
        price = Decimal(str(value))
        index = (price / _PRICE_BASE * 100).quantize(Decimal("0.01"))
        return str(index)
    except Exception:
        return None


def _mask_node(node: Any) -> Any:
    """递归遍历序列化后的字典/列表，对命中字段名的值做脱敏替换。

    遍历策略：
    - dict  → 对每个 key/value 递归，命中价格/数量/金额键时在进入子节点前替换值。
    - list  → 对每个元素递归（元素自身不带键名，不直接替换）。
    - 叶值  → 由所在 dict 的键名决定是否替换。
    """
    if isinstance(node, dict):
        result: dict[str, Any] = {}
        for k, v in node.items():
            if k in _PRICE_KEYS:
                result[k] = _to_price_index(v)
            else:
                result[k] = _mask_node(v)
        return result
    if isinstance(node, list):
        return [_mask_node(item) for item in node]
    return node


def _mask_for_llm(payload: dict[str, Any]) -> dict[str, Any]:
    """对工具序列化结果做 LLM 输出脱敏，返回脱敏后的新字典。

    只处理 data 子树（业务数据），不改 source/period/notes/ok/tool 等元信息，
    避免影响结构化断言和错误信封。
    """
    if "data" not in payload:
        return payload
    masked = dict(payload)
    masked["data"] = _mask_node(payload["data"])
    return masked


def _restrict_page(page: QueryPage, keep: Callable[[Any], bool], note: str) -> QueryPage:
    """把分页结果限制到会话绑定对象：只保留匹配条目，并同步 total/is_empty。"""
    items = [item for item in page.items if keep(item)]
    notes = list(page.notes)
    if not items:
        notes.append(note)
    return page.model_copy(
        update={
            "items": items,
            "total": len(items),
            "is_empty": page.is_empty or not items,
            "notes": tuple(notes),
        }
    )


def _page_payload(page: QueryPage) -> dict[str, Any]:
    """分页结果 → 统一外层结构（不含脱敏）。脱敏由 ToolCallGuard.invoke() 在记录原始值后统一执行。"""
    return {
        "source": page.source,
        "period": _dump_model(page.period) if page.period else None,
        "is_empty": page.is_empty,
        "missing_fields": list(page.missing_fields),
        "notes": list(page.notes),
        "data": {
            "items": [_dump_model(item) for item in page.items],
            "total": page.total,
            "skip": page.skip,
            "limit": page.limit,
            "truncated": page.truncated,
        },
    }


def _value_payload(value: QueryValue) -> dict[str, Any]:
    """聚合结果 → 统一外层结构（不含脱敏）。脱敏由 ToolCallGuard.invoke() 在记录原始值后统一执行。"""
    return {
        "source": value.source,
        "period": _dump_model(value.period) if value.period else None,
        "is_empty": value.is_empty,
        "missing_fields": list(value.missing_fields),
        "notes": list(value.notes),
        "data": _dump_model(value.value),
    }


def build_analysis_tools(
    *,
    session: Session,
    context: QueryContext,
    guard: ToolCallGuard | None = None,
    target: SessionTarget | None = None,
) -> list[BaseTool]:
    """创建绑定当前请求上下文与数据库会话的只读工具列表。

    参数：
        session：只读查询使用的同步 Session，由服务端请求作用域提供。
        context：服务端可信身份上下文，模型无法修改其中的 owner_id。
        guard：可选的调用守卫；EC-035 在整轮分析中复用一个实例以共享限额。

    返回 8 个 LangChain 工具，工具名固定，便于白名单与可观测统计。
    """
    guard = guard or ToolCallGuard()
    if target is None:
        target = guard.target
    if guard.masking is None:
        guard.bind_masking(
            MaskingService(context.owner_id, session, view_all=context.view_all)
        )

    # --- 商品 -----------------------------------------------------------------

    @tool
    def query_products(
        status: Annotated[
            Literal["active", "inactive", "archived"] | None,
            Field(description="商品状态过滤；不传表示全部状态"),
        ] = None,
        platform: Annotated[
            Literal[
                "taobao",
                "tmall",
                "jd",
                "pdd",
                "douyin",
                "xiaohongshu",
                "shopify",
                "other",
            ]
            | None,
            Field(description="平台过滤；不传表示全部平台"),
        ] = None,
        category: Annotated[
            str,
            Field(max_length=128, description="品类过滤，如「服装」；不传表示全部品类"),
        ] = "",
        min_price: Annotated[
            float,
            Field(ge=0, description="标价下限（含），单位与商品币种一致；不传表示无下限"),
        ] = -1,
        max_price: Annotated[
            float,
            Field(ge=0, description="标价上限（含），单位与商品币种一致；不传表示无上限"),
        ] = -1,
        skip: Annotated[int, Field(ge=0, description="分页偏移，从 0 开始")] = 0,
        limit: Annotated[
            int,
            Field(ge=1, le=MAX_TOOL_LIMIT, description=f"返回条数，1-{MAX_TOOL_LIMIT}"),
        ] = DEFAULT_TOOL_LIMIT,
        product_id: Annotated[
            str | None, Field(description="自有商品 UUID，精确匹配；已知 ID 时直接传入，禁止按 UUID 猜分页位置")
        ] = None,
        sku: Annotated[
            str | None, Field(min_length=1, max_length=128, description="SKU 精确匹配，可传真实 SKU 或 query_products 返回的 SKU 别名；跨平台同名时须结合 platform 或请用户确认")
        ] = None,
        title: Annotated[
            str | None, Field(min_length=1, max_length=200, description="商品名称（标题）子串匹配，大小写不敏感；用户只给商品名时用它定位，返回多个候选时结合 platform 或请用户确认")
        ] = None,
    ) -> str:
        """查询当前账号的商品列表（只读）。

        返回商品 id、SKU、标题、平台、状态、标价和币种。
        查询销售、库存或竞品价差前，先用本工具取得商品 id。
        已知商品 ID 或 SKU 时优先使用 product_id / sku 精确筛选，不要遍历分页。
        多个筛选按 AND 组合；SKU 在同账号同平台内唯一，跨平台多候选时不得任意选择。
        支持按品类过滤：分析某个品类时先传 category 精确筛选，
        避免逐页翻全量商品再在模型侧挑选。
        支持按标价过滤：min_price/max_price 均含边界值，
        list_price 为 null 的商品不参与价格过滤。
        不返回其他账号的数据；total 为过滤后的总数，truncated=True 时需分页。
        """
        arguments = {
            "status": status,
            "platform": platform,
            "category": category or None,
            "min_price": min_price if min_price >= 0 else None,
            "max_price": max_price if max_price >= 0 else None,
            "skip": skip,
            "limit": limit,
            "product_id": product_id,
            "sku": sku,
            "title": title,
        }

        def operation() -> dict[str, Any]:
            resolved_sku = sku
            if sku is not None and SKU_ALIAS_PATTERN.fullmatch(sku):
                masking = guard.masking
                resolved_sku = (
                    masking.resolve_alias(sku) if masking is not None else None
                )
                if not resolved_sku:
                    raise QueryError(
                        QueryErrorCode.invalid_argument,
                        "sku 是无效的 SKU 别名：请用 query_products 重新获取别名，或改用 product_id。",
                    )
            page = query_service.list_products(
                session,
                context,
                skip=skip,
                limit=limit,
                status=ProductStatus(status) if status else None,
                platform=Platform(platform) if platform else None,
                category=category or None,
                min_price=Decimal(str(min_price)) if min_price >= 0 else None,
                max_price=Decimal(str(max_price)) if max_price >= 0 else None,
                product_id=_parse_uuid(product_id, "product_id") if product_id is not None else None,
                sku=resolved_sku,
                title=title,
            )
            if target is not None and target.kind == "product":
                page = _restrict_page(
                    page,
                    lambda item: item.id == target.id,
                    "结果中不包含会话绑定的商品；如需查询请改用该商品的 product_id。",
                )
            return _page_payload(page)

        return guard.invoke("query_products", arguments, operation)

    # --- 销售 -----------------------------------------------------------------

    @tool
    def query_product_sales(
        product_id: Annotated[str, Field(description="商品 UUID，来自 query_products")],
        date_from: Annotated[
            date, Field(description="业务日起始（含），格式 YYYY-MM-DD")
        ],
        date_to: Annotated[
            date, Field(description="业务日结束（含），格式 YYYY-MM-DD")
        ],
        include_trend: Annotated[
            bool,
            Field(description="是否附带逐日趋势点；仅区间不超过 62 天时返回"),
        ] = False,
    ) -> str:
        """查询单个商品在业务日区间内的销售汇总（只读）。

        返回销售额、销量、订单数、币种、有订单天数和指标口径。
        销售额为已扣除退款后的净额；无订单时 total 为 0、is_empty=true，不补 0。
        include_trend=true 时附带按业务日升序的趋势点（无销售的日期不补点）。
        """
        arguments = {
            "product_id": product_id,
            "date_from": date_from,
            "date_to": date_to,
            "include_trend": include_trend,
        }

        def operation() -> dict[str, Any]:
            pid = _parse_uuid(product_id, "product_id")
            aggregate = query_service.sales_aggregate(
                session,
                context,
                product_id=pid,
                date_from=date_from,
                date_to=date_to,
            )
            payload = _value_payload(aggregate)

            if include_trend:
                days = (date_to - date_from).days + 1
                if days > MAX_TOOL_TREND_DAYS:
                    # 不静默返回部分趋势：明确说明原因，让模型缩小范围。
                    payload["notes"] = [
                        *payload["notes"],
                        f"trend omitted: range is {days} days and exceeds "
                        f"{MAX_TOOL_TREND_DAYS}; narrow the range to include per-day points",
                    ]
                else:
                    trend = query_service.product_trend(
                        session,
                        context,
                        product_id=pid,
                        date_from=date_from,
                        date_to=date_to,
                    )
                    # 趋势门面返回 QueryValue[ProductTrend]，逐日点保存在 value.points，
                    # 并非分页列表；必须按聚合信封序列化，否则读取 items 会失败。
                    payload["trend"] = _value_payload(trend)

            return payload

        return guard.invoke("query_product_sales", arguments, operation)

    @tool
    def compare_sales_periods(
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
        allow_overlap: Annotated[
            bool, Field(description="两个区间重叠时是否仍允许对比；默认拒绝")
        ] = False,
    ) -> str:
        """对比同一商品在两个业务日区间的销售变化（只读）。

        返回基期与对比期聚合值，以及销售额、销量、订单数三项变化率。
        变化率由代码计算，不要自行做除法；基期为 0 时 status=not_computable。
        两个区间默认不允许重叠，重叠时先调整区间或显式设置 allow_overlap=true。
        """
        arguments = {
            "product_id": product_id,
            "base_date_from": base_date_from,
            "base_date_to": base_date_to,
            "current_date_from": current_date_from,
            "current_date_to": current_date_to,
            "allow_overlap": allow_overlap,
        }

        def operation() -> dict[str, Any]:
            pid = _parse_uuid(product_id, "product_id")
            comparison = query_service.sales_compare(
                session,
                context,
                product_id=pid,
                base_from=base_date_from,
                base_to=base_date_to,
                current_from=current_date_from,
                current_to=current_date_to,
                allow_overlap=allow_overlap,
            )
            return _value_payload(comparison)

        return guard.invoke("compare_sales_periods", arguments, operation)

    # --- 库存 -----------------------------------------------------------------

    @tool
    def query_inventory(
        product_id: Annotated[str, Field(description="商品 UUID，来自 query_products")],
        as_of: Annotated[
            datetime | None,
            Field(description="当前库存的截止时刻（带时区）；不传表示现在"),
        ] = None,
        include_history: Annotated[
            bool, Field(description="是否附带库存快照历史；需要同时给出 start 和 end")
        ] = False,
        start: Annotated[
            datetime | None, Field(description="历史窗口起始（UTC 半开区间，含）")
        ] = None,
        end: Annotated[
            datetime | None, Field(description="历史窗口结束（UTC 半开区间，不含）")
        ] = None,
        skip: Annotated[int, Field(ge=0, description="历史记录分页偏移")] = 0,
        limit: Annotated[
            int,
            Field(
                ge=1, le=MAX_TOOL_LIMIT, description=f"历史记录条数，1-{MAX_TOOL_LIMIT}"
            ),
        ] = DEFAULT_TOOL_LIMIT,
    ) -> str:
        """查询单个商品的当前库存，可选附带库存快照历史（只读）。

        当前库存 = 截止 as_of 的最新快照；数量为 null 表示未知，不等于 0。
        状态 known/unknown 分别表示数量已知/未知，no_data 表示从未采集。
        历史按 observed_at 升序返回，每行含采集延迟，可用于判断数据新鲜度。
        """
        arguments = {
            "product_id": product_id,
            "as_of": as_of,
            "include_history": include_history,
            "start": start,
            "end": end,
            "skip": skip,
            "limit": limit,
        }

        def operation() -> dict[str, Any]:
            pid = _parse_uuid(product_id, "product_id")
            current = query_service.inventory_current(
                session, context, product_id=pid, as_of=as_of
            )
            payload = _value_payload(current)

            if include_history:
                if start is None or end is None:
                    raise QueryError(
                        QueryErrorCode.invalid_argument,
                        "start and end are required when include_history=true",
                    )
                history = query_service.inventory_history(
                    session,
                    context,
                    product_id=pid,
                    start=start,
                    end=end,
                    skip=skip,
                    limit=limit,
                )
                payload["history"] = _page_payload(history)

            return payload

        return guard.invoke("query_inventory", arguments, operation)

    # --- 促销 -----------------------------------------------------------------

    @tool
    def query_promotions(
        start: Annotated[
            datetime | None,
            Field(description="促销窗口起始（UTC 半开区间）；需与 end 同时给出"),
        ] = None,
        end: Annotated[
            datetime | None,
            Field(description="促销窗口结束（UTC 半开区间）；需与 start 同时给出"),
        ] = None,
        status: Annotated[
            Literal["draft", "scheduled", "active", "ended", "cancelled"] | None,
            Field(description="促销状态过滤；商品模式默认包含待开始、进行中和已结束活动，店铺模式不传表示全部"),
        ] = None,
        skip: Annotated[int, Field(ge=0, description="分页偏移")] = 0,
        limit: Annotated[
            int,
            Field(ge=1, le=MAX_TOOL_LIMIT, description=f"返回条数，1-{MAX_TOOL_LIMIT}"),
        ] = DEFAULT_TOOL_LIMIT,
        product_id: Annotated[
            str | None, Field(description="自有商品 UUID；给出时仅查询关联该商品的促销，必须同时给出 start/end")
        ] = None,
    ) -> str:
        """查询当前账号的促销活动（只读，不含发布或修改能力）。

        返回活动名称、状态、折扣类型与折扣值、起止时间、关联商品数和数据告警。
        折扣值原样返回，不做折扣叠加计算，也不给出最终成交价。
        start 与 end 必须同时给出或同时省略。
        分析具体商品销量原因时必须传 product_id，读取 promotion_products 中的实际关联；
        不得把店铺其他商品的活动当作该商品的促销。
        """
        arguments = {
            "start": start,
            "end": end,
            "status": status,
            "skip": skip,
            "limit": limit,
            "product_id": product_id,
        }

        def operation() -> dict[str, Any]:
            page = query_service.promotions(
                session,
                context,
                start=start,
                end=end,
                status=PromotionStatus(status) if status else None,
                skip=skip,
                limit=limit,
                product_id=_parse_uuid(product_id, "product_id") if product_id is not None else None,
            )
            return _page_payload(page)

        return guard.invoke("query_promotions", arguments, operation)

    # --- 竞品 -----------------------------------------------------------------

    @tool
    def query_competitors(
        competitor_id: Annotated[
            str | None,
            Field(
                description="竞品 UUID；给出时返回该竞品下的竞品商品，不传则返回竞品列表"
            ),
        ] = None,
        skip: Annotated[int, Field(ge=0, description="分页偏移")] = 0,
        limit: Annotated[
            int,
            Field(ge=1, le=MAX_TOOL_LIMIT, description=f"返回条数，1-{MAX_TOOL_LIMIT}"),
        ] = DEFAULT_TOOL_LIMIT,
    ) -> str:
        """查询当前账号的竞品列表，或指定竞品下的竞品商品（只读）。

        不传 competitor_id：返回竞品 id、名称、平台、状态。
        传入 competitor_id：返回竞品商品 id、外部 ID、名称和记录时间；
        其中竞品商品 id 用于 query_competitor_snapshots 和 compare_competitor_prices。
        其他账号的竞品 id 只会得到空结果，不会返回数据。
        """
        arguments = {"competitor_id": competitor_id, "skip": skip, "limit": limit}

        def operation() -> dict[str, Any]:
            if competitor_id is not None:
                cid = _parse_uuid(competitor_id, "competitor_id")
                page = query_service.competitor_products(
                    session, context, competitor_id=cid, skip=skip, limit=limit
                )
            else:
                page = query_service.competitors(
                    session, context, skip=skip, limit=limit
                )
            if target is not None and target.kind == "competitor_product":
                page = _restrict_page(
                    page,
                    lambda item: item.id == target.id,
                    "该竞品下没有会话绑定的竞品商品。",
                )
                if not page.items:
                    raise QueryError(
                        QueryErrorCode.session_target_mismatch,
                        "该竞品下没有会话绑定的竞品商品，请确认 competitor_id 是否正确。",
                    )
            return _page_payload(page)

        return guard.invoke("query_competitors", arguments, operation)

    @tool
    def query_competitor_snapshots(
        competitor_product_id: Annotated[
            str, Field(description="竞品商品 UUID，来自 query_competitors")
        ],
        start: Annotated[datetime, Field(description="窗口起始（UTC 半开区间，含）")],
        end: Annotated[datetime, Field(description="窗口结束（UTC 半开区间，不含）")],
        status: Annotated[
            Literal["ok", "missing", "error", "unsupported"] | None,
            Field(description="采集状态过滤；建议只看 ok"),
        ] = None,
        skip: Annotated[int, Field(ge=0, description="分页偏移")] = 0,
        limit: Annotated[
            int,
            Field(ge=1, le=MAX_TOOL_LIMIT, description=f"返回条数，1-{MAX_TOOL_LIMIT}"),
        ] = DEFAULT_TOOL_LIMIT,
    ) -> str:
        """查询竞品商品在时间窗口内的价格快照历史（只读）。

        每行含现价、划线价、币种、评分、采集状态、观测时间和采集时间；
        conflict=true 表示同一观测时刻存在多来源且价格口径不一致，不择一合并。
        只返回当前账号的数据；跨账号的竞品商品 id 返回 not_found。
        """
        arguments = {
            "competitor_product_id": competitor_product_id,
            "start": start,
            "end": end,
            "status": status,
            "skip": skip,
            "limit": limit,
        }

        def operation() -> dict[str, Any]:
            cpid = _parse_uuid(competitor_product_id, "competitor_product_id")
            page = query_service.competitor_snapshots(
                session,
                context,
                competitor_product_id=cpid,
                start=start,
                end=end,
                status=SnapshotStatus(status) if status else None,
                skip=skip,
                limit=limit,
            )
            return _page_payload(page)

        return guard.invoke("query_competitor_snapshots", arguments, operation)

    @tool
    def compare_competitor_prices(
        product_id: Annotated[
            str | None,
            Field(description="自有商品 UUID：与关联竞品比价，返回每个竞品的价差"),
        ] = None,
        competitor_product_id: Annotated[
            str | None,
            Field(description="竞品商品 UUID：对比其两个快照之间的价格变化"),
        ] = None,
        base_snapshot_id: Annotated[
            str | None, Field(description="基期快照 UUID；不传由服务端选择基线")
        ] = None,
        current_snapshot_id: Annotated[
            str | None, Field(description="对比期快照 UUID；不传由服务端选择最新快照")
        ] = None,
    ) -> str:
        """对比竞品价格（只读），二选一传 product_id 或 competitor_product_id。

        - 传 product_id：返回自有商品与每个关联竞品的价差（自有价 - 竞品价），
          正数表示自有价更高；每个条目带 limitations 说明数据限制。
        - 传 competitor_product_id：返回两个快照之间的价格变化，
          可指定 base_snapshot_id 和 current_snapshot_id。
        两个都传或都不传都会返回参数错误；币种不同或证据不足时返回 not_computable。
        """
        arguments = {
            "product_id": product_id,
            "competitor_product_id": competitor_product_id,
            "base_snapshot_id": base_snapshot_id,
            "current_snapshot_id": current_snapshot_id,
        }

        def operation() -> dict[str, Any]:
            if product_id and competitor_product_id:
                raise QueryError(
                    QueryErrorCode.invalid_argument,
                    "pass either product_id or competitor_product_id, not both",
                )
            if competitor_product_id:
                cpid = _parse_uuid(competitor_product_id, "competitor_product_id")
                base = (
                    _parse_uuid(base_snapshot_id, "base_snapshot_id")
                    if base_snapshot_id
                    else None
                )
                current = (
                    _parse_uuid(current_snapshot_id, "current_snapshot_id")
                    if current_snapshot_id
                    else None
                )
                change = query_service.competitor_price_change(
                    session,
                    context,
                    competitor_product_id=cpid,
                    base_snapshot_id=base,
                    current_snapshot_id=current,
                )
                return _value_payload(change)
            if product_id:
                pid = _parse_uuid(product_id, "product_id")
                gap = query_service.competitor_price_gap(
                    session, context, product_id=pid
                )
                return _value_payload(gap)
            raise QueryError(
                QueryErrorCode.invalid_argument,
                "one of product_id or competitor_product_id is required",
            )

        return guard.invoke("compare_competitor_prices", arguments, operation)

    # --- 跨商品销售排名 ---------------------------------------------------------

    @tool
    def rank_products_by_sales(
        date_from: Annotated[
            date, Field(description="起始日期，YYYY-MM-DD（业务时区）")
        ],
        date_to: Annotated[date, Field(description="结束日期，YYYY-MM-DD（业务时区）")],
        sort_by: Annotated[
            Literal["revenue", "units", "orders"],
            Field(description="排序指标：revenue 销售额 / units 销量 / orders 订单数"),
        ] = "revenue",
        sort_order: Annotated[
            Literal["desc", "asc"],
            Field(description="desc 为 Top 排名，asc 为 Bottom 排名"),
        ] = "desc",
        limit: Annotated[
            int,
            Field(ge=1, le=MAX_TOOL_LIMIT, description=f"返回条数，1-{MAX_TOOL_LIMIT}"),
        ] = DEFAULT_TOOL_LIMIT,
    ) -> str:
        """跨商品销售排名（只读，一次调用覆盖全部商品，无需逐个商品查询）。

        回答「最近 N 天销售最好/最差的商品」「哪个商品销量最高」这类问题时，
        必须用本工具，而不是逐个商品调用 query_product_sales。
        返回每个商品的 product_id、SKU、标题、平台、币种、总销售额、
        总销量和订单数；排序键和方向由参数指定。
        无销售数据时返回空列表和说明，不编造排名。
        """
        arguments = {
            "date_from": date_from,
            "date_to": date_to,
            "sort_by": sort_by,
            "sort_order": sort_order,
            "limit": limit,
        }

        def operation() -> dict[str, Any]:
            page = query_service.product_rank(
                session,
                context,
                date_from=date_from,
                date_to=date_to,
                sort_by=sort_by,
                sort_order=sort_order,
                limit=limit,
            )
            return _page_payload(page)

        return guard.invoke("rank_products_by_sales", arguments, operation)

    # --- 退款率 ---------------------------------------------------------------

    @tool
    def query_refund_rate(
        product_id: Annotated[str, Field(description="商品 UUID，来自 query_products")],
        date_from: Annotated[date, Field(description="起始日期，YYYY-MM-DD（业务时区）")],
        date_to: Annotated[date, Field(description="结束日期，YYYY-MM-DD（业务时区）")],
    ) -> str:
        """查询单商品在业务日区间内的退款率档位与趋势（只读）。

        退款率 = 区间退款金额合计 / 区间净销售额合计，只统计两项都已知的日期。
        返回退款率档位（none/low/medium/high/unknown）与相对前一个等长区间的趋势；
        不返回退款金额与精确退款率。无有效数据时返回 not_computable。
        """
        arguments = {
            "product_id": product_id,
            "date_from": date_from,
            "date_to": date_to,
        }

        def operation() -> dict[str, Any]:
            pid = _parse_uuid(product_id, "product_id")
            result = query_service.refund_rate(
                session,
                context,
                product_id=pid,
                date_from=date_from,
                date_to=date_to,
            )
            return _value_payload(result)

        return guard.invoke("query_refund_rate", arguments, operation)

    # --- 毛利安全垫 -----------------------------------------------------------

    @tool
    def query_margin_cushion(
        product_id: Annotated[str, Field(description="商品 UUID，来自 query_products")],
    ) -> str:
        """查询单商品的毛利安全垫档位（只读）。

        安全垫 =（标价 − 当前生效成本 − 当前生效费用）/ 标价。
        返回档位（negative/thin/normal/healthy/unknown）与口径限制；
        不返回成本、费用与标价的具体金额。缺标价或缺成本时返回 not_computable。
        """
        arguments = {"product_id": product_id}

        def operation() -> dict[str, Any]:
            pid = _parse_uuid(product_id, "product_id")
            result = query_service.margin_cushion(session, context, product_id=pid)
            return _value_payload(result)

        return guard.invoke("query_margin_cushion", arguments, operation)

    return [
        query_products,
        query_product_sales,
        compare_sales_periods,
        query_inventory,
        query_promotions,
        query_competitors,
        query_competitor_snapshots,
        compare_competitor_prices,
        rank_products_by_sales,
        query_refund_rate,
        query_margin_cushion,
    ]


# 白名单工具名：供 Agent 注册校验、SSE 事件过滤和审计统计使用。
ANALYSIS_TOOL_NAMES: tuple[str, ...] = (
    "query_products",
    "query_product_sales",
    "compare_sales_periods",
    "query_inventory",
    "query_promotions",
    "query_competitors",
    "query_competitor_snapshots",
    "compare_competitor_prices",
    "rank_products_by_sales",
    "query_refund_rate",
    "query_margin_cushion",
)
