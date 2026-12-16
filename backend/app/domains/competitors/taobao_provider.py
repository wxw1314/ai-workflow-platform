"""淘宝官方 TOP 商品价格，只保存 item.price，不推断促销价或 SKU 价。"""

import hashlib
import hmac
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.domains.competitors.provider import ProviderConfig
from app.domains.competitors.provider_http import HttpProvider
from app.domains.competitors.provider_schemas import (
    ProviderBlockedError,
    ProviderObservation,
    ProviderRequest,
    ProviderSchemaError,
)
from app.models_ecommerce import SnapshotStatus


def sign_top(parameters: dict[str, str], secret: str) -> str:
    """按 TOP 规则生成签名：参数名排序后拼接名称和值，排除 sign 本身。"""
    # 对原始参数字符串签名，表单编码交给 HTTP 客户端，避免提前编码导致验签失败。
    message = "".join(
        key + value for key, value in sorted(parameters.items()) if key != "sign"
    )
    # TOP 的 sign_method=hmac 对应 HMAC-MD5，结果使用大写十六进制。
    return hmac.new(secret.encode(), message.encode(), hashlib.md5).hexdigest().upper()


class TaobaoProvider(HttpProvider):
    """将官方商品接口适配为统一价格观察结果；数据库写入由采集 Service 负责。"""

    # TOP 通过表单中的 method 区分接口，请求路径不包含商品 ID。
    path_template = "/router/rest"

    def __init__(
        self,
        *,
        app_key: str,
        app_secret: str,
        session: str | None = None,
        **kwargs: Any,
    ) -> None:
        if not app_key or not app_secret:
            raise ProviderBlockedError("taobao credentials not configured")
        self._app_key = app_key
        self._app_secret = app_secret
        self._session = session
        # 固定官方域名；同一进程复用此实例，才能共享每秒一次的限流窗口。
        super().__init__(
            config=ProviderConfig(
                key="taobao_top",
                allowed_hosts=frozenset({"eco.taobao.com"}),
                rate_limit=1,
                rate_period_seconds=1,
            ),
            base_url="https://eco.taobao.com",
            **kwargs,
        )

    def request_options(self, request: ProviderRequest) -> tuple[str, dict[str, Any]]:
        """构造当前这次尝试的签名表单，重试时重新生成北京时间戳及签名。"""
        # 通用 Provider 允许字母等字符，淘宝适配器进一步限定为 ASCII 数字商品 ID。
        if not request.external_id.isascii() or not request.external_id.isdigit():
            raise ProviderSchemaError("taobao external_id must be numeric")
        params = {
            "method": "taobao.item.get",
            "app_key": self._app_key,
            "sign_method": "hmac",
            "format": "json",
            "v": "2.0",
            "timestamp": datetime.now(ZoneInfo("Asia/Shanghai")).strftime(
                "%Y-%m-%d %H:%M:%S"
            ),
            # 只读取身份校验与价格快照所需字段，避免采集无关商品内容。
            "fields": "num_iid,price",
            "num_iid": request.external_id,
        }
        if self._session:
            # 授权凭据仅由服务端注入，具体是否必需取决于实际应用权限。
            params["session"] = self._session
        params["sign"] = sign_top(params, self._app_secret)
        # 敏感参数放在 HTTPS POST 表单中，避免进入 URL 和常见访问日志。
        return "POST", {"data": params}

    def parse(self, payload: Any, request: ProviderRequest) -> ProviderObservation:
        """校验响应身份和价格，转换为标准 DTO，不把缺失字段推测为实际值。"""
        if not isinstance(payload, dict):
            raise ProviderSchemaError("taobao response missing")
        if "error_response" in payload:
            # 不回显供应商消息，可能包含签名、凭据和请求参数。
            raise ProviderBlockedError(
                "taobao API rejected request; check permissions and quota"
            )
        response = payload.get("item_get_response")
        item = response.get("item") if isinstance(response, dict) else None
        # 防止平台返回其他商品的数据后，被错误地写入当前竞品的历史快照。
        if (
            not isinstance(item, dict)
            or str(item.get("num_iid")) != request.external_id
        ):
            raise ProviderSchemaError("taobao item identity missing or mismatched")
        price = item.get("price")
        # Python 的 bool 属于 int 子类，必须显式排除，防止 True 被当成价格 1。
        if not isinstance(price, (str, int, float)) or isinstance(price, bool):
            raise ProviderSchemaError("taobao price missing or invalid")
        return ProviderObservation(
            status=SnapshotStatus.ok,
            # 接口未提供价格更新时间；这里只记录本次观察时间，不冒充来源更新时间。
            observed_at=datetime.now(UTC),
            currency="CNY",
            # 保留 item.price 口径；金额精度、正数及有限值由标准 DTO 校验。
            price=price,
            source_ref=f"taobao_top:item:{request.external_id}:price",
        )
