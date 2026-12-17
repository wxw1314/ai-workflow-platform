"""分析请求的可信业务日期与相对日期解析，不依赖模型计算日期。"""

import calendar
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

MAX_DAYS = 366
_NUM = r"[0-9零〇一二两三四五六七八九十百]+"
_UNIT = r"天|日|个星期|星期|个周|周|个月|月|年"
_RELATIVE = re.compile(
    rf"(?P<prefix>最近|近|过去|前)(?:的)?\s*(?P<count>{_NUM})\s*(?P<unit>{_UNIT})"
)
_AGO = re.compile(rf"(?P<count>{_NUM})\s*(?P<unit>{_UNIT})\s*(?:以前|之前|前)")
_EXPLICIT = re.compile(r"(\d{4})[-年/](\d{1,2})[-月/](\d{1,2})日?")
_DAY_TOOLS = {"rank_products_by_sales", "query_product_sales"}
_INSTANT_TOOLS = {"query_competitor_snapshots", "query_promotions"}


class TimeRangeRequired(ValueError):
    """用户尚未提供可确定的查询窗口；模型补写参数不能代替用户确认。"""

    def payload(self) -> dict[str, Any]:
        return {
            "ok": False,
            "code": "time_range_required",
            "needs_clarification": True,
            "missing_fields": ["date_from", "date_to"],
            "message": "尚未确定查询日期，请先向用户确认时间范围；本轮不要猜测日期或继续重试查询。",
        }


def _number(text: str) -> int:
    if text.isascii() and text.isdigit():
        return int(text)
    values = {
        "零": 0,
        "〇": 0,
        "一": 1,
        "二": 2,
        "两": 2,
        "三": 3,
        "四": 4,
        "五": 5,
        "六": 6,
        "七": 7,
        "八": 8,
        "九": 9,
    }
    total = current = 0
    for char in text:
        if char in values:
            current = values[char]
        else:
            total += (current or 1) * {"十": 10, "百": 100}[char]
            current = 0
    return total + current


def _months_before(day: date, months: int) -> date:
    index = day.year * 12 + day.month - 1 - months
    year, month = divmod(index, 12)
    month += 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


@dataclass(frozen=True)
class QueryDateContext:
    today: date
    timezone: str
    date_from: date | None = None
    date_to: date | None = None
    error: str | None = None

    def prompt(self) -> str:
        text = (
            f"## 服务端时间上下文\n当前业务日期：{self.today.isoformat()}；"
            f"业务时区：{self.timezone}。相对日期必须以此为准，不得猜测年份。\n"
            "用户明确指定的时间范围在首次规划、重规划和成文阶段均须保持；"
            "无数据应说明缺失，不得自动扩大到30天或更换年份。"
        )
        if self.error:
            return f"{text}\n日期解析提示：{self.error}；请用户澄清，不得猜测一个默认范围。"
        if self.date_from is not None:
            start, end = self.utc_window()
            text += (
                f"\n后端确定的查询范围（含首尾）：{self.date_from} 至 {self.date_to}，"
                f"共 {(self.date_to - self.date_from).days + 1} 天。"
                f"UTC 半开区间：[{start}, {end})。以此填写 date_from/date_to 或 start/end；"
                "比较工具的 current_date_from/current_date_to 使用此范围，基期需按比较口径另定。"
            )
        else:
            text += (
                "\n后端尚未确定唯一查询窗口。时间相关工具会返回 time_range_required；"
                "不要替用户编造日期，必须先询问用户。商品列表、当前库存等不需要范围的查询仍可执行。"
            )
        return text

    def utc_window(self) -> tuple[str, str]:
        zone = ZoneInfo(self.timezone)
        start = datetime.combine(self.date_from, time.min, zone).astimezone(UTC)
        end = datetime.combine(
            self.date_to + timedelta(days=1), time.min, zone
        ).astimezone(UTC)
        return start.isoformat(), end.isoformat()

    def normalize_args(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        """仅约束工具已有的时间参数；比较基期、对象 ID 和其他参数不被改写。"""
        timed = tool in _DAY_TOOLS | _INSTANT_TOOLS | {"compare_sales_periods"}
        if tool == "query_inventory":
            # 不带历史／时点参数的当前库存查询不需要用户提供日期。
            timed = bool(
                args.get("include_history")
                or args.get("as_of")
                or args.get("start")
                or args.get("end")
            )
        if timed and (self.error or self.date_from is None):
            raise TimeRangeRequired(self.error or "请先确定查询时间范围")
        if not timed:
            return dict(args)
        args = dict(args)
        if tool in _DAY_TOOLS:
            args.update(
                date_from=self.date_from.isoformat(), date_to=self.date_to.isoformat()
            )
        elif tool == "compare_sales_periods":
            args.update(
                current_date_from=self.date_from.isoformat(),
                current_date_to=self.date_to.isoformat(),
            )
        elif tool in _INSTANT_TOOLS or (
            tool == "query_inventory" and args.get("include_history")
        ):
            start, end = self.utc_window()
            args.update(start=start, end=end)
        if tool == "query_inventory" and args.get("as_of"):
            args["as_of"] = (
                datetime.fromisoformat(self.utc_window()[1]) - timedelta(microseconds=1)
            ).isoformat()
        return args


def resolve_date_context(
    query: str, *, now: datetime | None = None, timezone: str = "Asia/Shanghai"
) -> QueryDateContext:
    """最近N天含今天；前N天/周/月截至昨天；N天/周/月前为对应单个业务日。"""
    now = now if now is not None else datetime.now(UTC)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    today = now.astimezone(ZoneInfo(timezone)).date()
    base = QueryDateContext(today=today, timezone=timezone)
    try:
        explicit = [
            date(*(int(v) for v in match.groups()))
            for match in _EXPLICIT.finditer(query)
        ]
        matches = list(_RELATIVE.finditer(query))
        ago_matches = list(_AGO.finditer(query))
        # 两个以上窗口属于对比等复合语义，保留用户原意，由模型结合可信日期规划。
        relative_count = len(matches) + len(ago_matches)
        if relative_count > 1 or (explicit and relative_count) or len(explicit) > 2:
            return base
        if len(explicit) == 2:
            start, end = explicit
        elif explicit:
            # 明确的单个日期按当天处理，不擅自扩成最近N天。
            start = end = explicit[0]
        elif matches or ago_matches:
            match = (matches or ago_matches)[0]
            count = _number(match["count"])
            unit = match["unit"]
            if count < 1 or count > MAX_DAYS:
                raise ValueError("日期数量必须大于0且查询范围不超过366天")
            if unit in ("天", "日", "周", "星期", "个周", "个星期"):
                span = count * (7 if unit in ("周", "星期", "个周", "个星期") else 1)
                anchor = today - timedelta(days=span)
            else:
                anchor = _months_before(today, count * (12 if unit == "年" else 1))
            if ago_matches:
                # “两周前”是14天前当天，与“前两周”的14天滚动窗口区分。
                start = end = anchor
            elif match["prefix"] == "前":
                start, end = anchor, today - timedelta(days=1)
            else:
                start, end = anchor + timedelta(days=1), today
        elif re.search(r"(?:最近|近|过去)半个月", query):
            start, end = today - timedelta(days=14), today
        elif "上个月" in query or "上月" in query:
            end = today.replace(day=1) - timedelta(days=1)
            start = end.replace(day=1)
        elif "这个月" in query or "本月" in query:
            start, end = today.replace(day=1), today
        elif "上周" in query:
            end = today - timedelta(days=today.weekday() + 1)
            start = end - timedelta(days=6)
        elif "本周" in query or "这周" in query:
            start, end = today - timedelta(days=today.weekday()), today
        elif "前天" in query:
            start = end = today - timedelta(days=2)
        elif "昨天" in query or "昨日" in query:
            start = end = today - timedelta(days=1)
        elif "今天" in query or "今日" in query:
            start = end = today
        else:
            return base
        span = (end - start).days + 1
        if not 1 <= span <= MAX_DAYS:
            raise ValueError("起止日期需有序，且查询范围必须为1～366天")
        return QueryDateContext(today, timezone, start, end)
    except ValueError, OverflowError:
        return QueryDateContext(
            today, timezone, error="无法确定有效日期范围，查询跨度须为1～366天"
        )


def resolve_conversation_date_context(
    user_queries: list[str],
    *,
    now: datetime,
    timezone: str,
) -> QueryDateContext:
    """追问可继承用户前文的日期；不信任助手或工具消息里由模型填写的日期。"""
    for query in reversed(user_queries):
        context = resolve_date_context(query, now=now, timezone=timezone)
        if context.date_from is not None or context.error:
            return context
        if re.search(r"年|月|周|星期|天|日|季度|期间|双1[12]|双十[一二]|大促|节|旺季|淡季|最近|过去|\d{4}[-/]", query):
            # 用户提出新的含糊时间条件时，不能偷偷沿用上一轮的旧窗口。
            return context
    return resolve_date_context("", now=now, timezone=timezone)
