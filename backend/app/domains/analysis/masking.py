"""经营分析脱敏基础设施：密钥派生、SKU 别名映射、揭示表与流式水合。

密钥派生：
- 租户密钥 = HKDF-SHA256(SECRET_KEY, salt=owner_id, info=b"analysis-masking")，
  前 32 字节 HMAC 用，后 32 字节 AES-256-GCM 用。不落库。
"""

import hmac
import hashlib
import json
import os
import re
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlmodel import Session, select

from app.core.config import settings
from app.domains.analysis.masking_policy import SKU_ALIAS_PATTERN
from app.models_ecommerce import (
    Product,
    ProductDailyMetric,
    PromotionProduct,
)
from app.domains.analysis.masking_models import AnalysisSkuAlias, AnalysisTurnReveal

_ALIAS_PREFIX = "s_"
_ALIAS_LEN = 8
_ALIAS_MAX_LEN = 32
_NONCE_LEN = 12


def derive_owner_keys(
    owner_id: uuid.UUID | None, *, secret: str | None = None
) -> tuple[bytes, bytes]:
    """从主密钥派生租户 HMAC 键与 AES 键。"""
    material = (secret if secret is not None else settings.SECRET_KEY).encode()
    salt = owner_id.bytes if owner_id is not None else b""
    derived = HKDF(
        algorithm=hashes.SHA256(),
        length=64,
        salt=salt,
        info=b"analysis-masking",
    ).derive(material)
    return derived[:32], derived[32:]


def seal(key: bytes, data: dict[str, Any]) -> bytes:
    """AES-256-GCM 加密字典：nonce(12) + ciphertext+tag。"""
    nonce = os.urandom(_NONCE_LEN)
    ciphertext = AESGCM(key).encrypt(
        nonce, json.dumps(data, ensure_ascii=False).encode(), None
    )
    return nonce + ciphertext


def open_sealed(key: bytes, token: bytes) -> dict[str, Any]:
    """解密 seal() 输出；认证失败抛 ValueError。"""
    nonce, ciphertext = token[:_NONCE_LEN], token[_NONCE_LEN:]
    plain = AESGCM(key).decrypt(nonce, ciphertext, None)
    return json.loads(plain.decode())


def _sku_hmac(owner_id: uuid.UUID | None, sku: str) -> tuple[str, bytes]:
    hmac_key, _enc_key = derive_owner_keys(owner_id)
    digest = hmac.new(hmac_key, sku.encode(), hashlib.sha256).hexdigest()
    return digest, hmac_key


def sku_alias(owner_id: uuid.UUID | None, sku: str) -> str:
    """确定性 SKU 别名：s_ + HMAC-SHA256(租户 HMAC 键, sku) 前 8 位十六进制。"""
    digest, _ = _sku_hmac(owner_id, sku)
    return _ALIAS_PREFIX + digest[:_ALIAS_LEN]


class AliasStore:
    """租户内 SKU ↔ 别名映射；惰性写入数据库并加密保存真实 SKU。"""

    def __init__(self, session: Session | None, owner_id: uuid.UUID | None) -> None:
        self._session = session
        self._owner_id = owner_id
        self._hmac_key, self._enc_key = derive_owner_keys(owner_id)

    def alias_for(self, sku: str) -> str:
        digest = hmac.new(self._hmac_key, sku.encode(), hashlib.sha256).hexdigest()
        length = _ALIAS_LEN
        alias = _ALIAS_PREFIX + digest[:length]
        if self._session is not None:
            existing = self._session.exec(
                select(AnalysisSkuAlias).where(
                    AnalysisSkuAlias.owner_id == self._owner_id,
                    AnalysisSkuAlias.sku_hmac == digest,
                )
            ).first()
            if existing is not None:
                return existing.alias
            while length < _ALIAS_MAX_LEN:
                taken = self._session.exec(
                    select(AnalysisSkuAlias).where(
                        AnalysisSkuAlias.owner_id == self._owner_id,
                        AnalysisSkuAlias.alias == alias,
                    )
                ).first()
                if taken is None:
                    break
                if taken.sku_hmac == digest:
                    return alias
                length += 4
                alias = _ALIAS_PREFIX + digest[:length]
            self._session.add(
                AnalysisSkuAlias(
                    owner_id=self._owner_id,
                    alias=alias,
                    sku_ciphertext=seal(self._enc_key, {"sku": sku}),
                    sku_hmac=digest,
                )
            )
            self._session.commit()
        return alias

    def resolve(self, alias: str) -> str | None:
        if self._session is None or not SKU_ALIAS_PATTERN.fullmatch(alias):
            return None
        row = self._session.exec(
            select(AnalysisSkuAlias).where(
                AnalysisSkuAlias.owner_id == self._owner_id,
                AnalysisSkuAlias.alias == alias,
            )
        ).first()
        if row is None:
            return None
        try:
            return open_sealed(self._enc_key, row.sku_ciphertext).get("sku")
        except (ValueError, KeyError):
            return None


@dataclass(frozen=True, slots=True)
class RevealEntry:
    """单条揭示记录：别名→真实 SKU，或证据→真实值/模型可见值。"""

    kind: str
    alias: str | None = None
    sku: str | None = None
    evidence_id: str | None = None
    metric: str | None = None
    value: str | None = None
    unit: str | None = None
    currency: str | None = None
    model_value: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "alias": self.alias,
            "sku": self.sku,
            "evidence_id": self.evidence_id,
            "metric": self.metric,
            "value": self.value,
            "unit": self.unit,
            "currency": self.currency,
            "model_value": self.model_value,
        }


@dataclass(slots=True)
class TurnReveal:
    turn_seq: int
    raw_payloads: list[dict[str, Any]] = field(default_factory=list)
    reveals: list[dict[str, Any]] = field(default_factory=list)

    @property
    def alias_map(self) -> dict[str, str]:
        return {
            r["alias"]: r["sku"]
            for r in self.reveals
            if r.get("kind") == "alias" and r.get("alias") and r.get("sku")
        }


def save_turn_reveal(
    session: Session,
    owner_id: uuid.UUID,
    thread_id: str,
    turn_seq: int,
    raw_payloads: list[dict[str, Any]],
    reveals: list[dict[str, Any]],
) -> None:
    """加密保存本轮原始 payload 与揭示表；已存在同轮记录时不覆盖。"""
    _hmac_key, enc_key = derive_owner_keys(owner_id)
    existing = session.exec(
        select(AnalysisTurnReveal).where(
            AnalysisTurnReveal.thread_id == thread_id,
            AnalysisTurnReveal.turn_seq == turn_seq,
        )
    ).first()
    if existing is not None:
        return
    session.add(
        AnalysisTurnReveal(
            owner_id=owner_id,
            thread_id=thread_id,
            turn_seq=turn_seq,
            payload_ciphertext=seal(
                enc_key, {"raw_payloads": raw_payloads, "reveals": reveals}
            ),
        )
    )
    session.commit()


def decrypt_turn_reveals(
    owner_id: uuid.UUID, rows: list[AnalysisTurnReveal]
) -> list[TurnReveal]:
    """解密已按归属过滤并排序的揭示行；认证失败的行跳过。"""
    _hmac_key, enc_key = derive_owner_keys(owner_id)
    result: list[TurnReveal] = []
    for row in rows:
        try:
            body = open_sealed(enc_key, row.payload_ciphertext)
        except ValueError:
            continue
        result.append(
            TurnReveal(
                turn_seq=row.turn_seq,
                raw_payloads=list(body.get("raw_payloads") or []),
                reveals=list(body.get("reveals") or []),
            )
        )
    return result


def load_turn_reveals(
    session: Session, owner_id: uuid.UUID, thread_id: str
) -> list[TurnReveal]:
    """读取并解密当前租户某线程的全部轮次揭示记录。"""
    rows = list(
        session.exec(
            select(AnalysisTurnReveal)
            .where(
                AnalysisTurnReveal.owner_id == owner_id,
                AnalysisTurnReveal.thread_id == thread_id,
            )
            .order_by(AnalysisTurnReveal.turn_seq)
        ).all()
    )
    return decrypt_turn_reveals(owner_id, rows)


class TokenAliasHydrator:
    """流式 token 的别名增量替换器：暂留可能是别名前缀的尾部，凑齐再替换。"""

    def __init__(self, alias_map: dict[str, str]) -> None:
        self._alias_map: dict[str, str] = dict(alias_map or {})
        self._buf = ""
        self._max_len = max((len(a) for a in self._alias_map), default=0)

    def update(self, alias_map: dict[str, str]) -> None:
        """工具执行过程中新产生的别名可能追加到本轮揭示表。"""
        if not alias_map:
            return
        self._alias_map.update(alias_map)
        self._max_len = max(self._max_len, max(len(a) for a in alias_map))

    def _hold_length(self, text: str) -> int:
        """返回需要暂留的尾部长度：该尾部是某个别名真前缀且尚未构成完整别名。"""
        if not self._alias_map:
            return 0
        limit = min(len(text), self._max_len - 1)
        for size in range(limit, 0, -1):
            tail = text[-size:]
            if any(
                len(alias) > size and alias.startswith(tail)
                for alias in self._alias_map
            ):
                return size
        return 0

    def _replace(self, text: str) -> str:
        if not self._alias_map:
            return text

        def repl(match: re.Match[str]) -> str:
            token = match.group(0)
            return self._alias_map.get(token, token)

        return SKU_ALIAS_PATTERN.sub(repl, text)

    def feed(self, text: str) -> str:
        self._buf += text
        hold = self._hold_length(self._buf)
        if hold:
            out = self._buf[:-hold]
            self._buf = self._buf[-hold:]
        else:
            out = self._buf
            self._buf = ""
        return self._replace(out)

    def flush(self) -> str:
        out = self._replace(self._buf)
        self._buf = ""
        return out


def hydrate_text(text: str, alias_map: dict[str, str] | None) -> str:
    """把文本中的 SKU 别名替换回真实 SKU。"""
    if not text or not alias_map:
        return text

    def repl(match: re.Match[str]) -> str:
        token = match.group(0)
        return alias_map.get(token, token)

    return SKU_ALIAS_PATTERN.sub(repl, text)


# ---------------------------------------------------------------------------
# MaskingService：把工具结果 payload 转成模型可见版本，并记录揭示表
# ---------------------------------------------------------------------------

from copy import deepcopy

from app.domains.analysis import masking_policy as policy


def _product(node: dict[str, Any], aliases: AliasStore, reveals: list[RevealEntry]) -> dict[str, Any]:
    out = deepcopy(node)
    sku = out.get("sku")
    if isinstance(sku, str) and sku:
        alias = aliases.alias_for(sku)
        out["sku"] = alias
        if not any(r.kind == "alias" and r.alias == alias for r in reveals):
            reveals.append(RevealEntry(kind="alias", alias=alias, sku=sku))
    if "list_price" in out:
        out["list_price"] = policy.price_index(
            None if out["list_price"] is None else __import__("decimal").Decimal(str(out["list_price"]))
        )
    return out


def _aggregate(node: dict[str, Any]) -> dict[str, Any]:
    out = deepcopy(node)
    for src, dst, base in (
        ("total_revenue", "gmv_index", policy.GMV_INDEX_BASE),
        ("total_units_sold", "units_index", policy.UNITS_INDEX_BASE),
        ("order_count", "orders_index", policy.ORDERS_INDEX_BASE),
    ):
        if src in out:
            value = out.pop(src)
            out[dst] = policy.scale_index(
                None if value is None else __import__("decimal").Decimal(str(value)), base
            )
    if "metric_definition" in out:
        out["unit_note"] = "金额与数量均为指数（GMV 1000 元 / 100 单 / 100 件 = 100），仅用于相对比较"
    return out


def _change(node: dict[str, Any]) -> dict[str, Any]:
    value = node.get("value")
    status = node.get("status", "unknown")
    tier = (
        policy.change_tier(__import__("decimal").Decimal(str(value)))
        if status == "computed" and value is not None
        else "unknown"
    )
    return {"status": status, "change_tier": tier}


def _price_point(node: dict[str, Any] | None) -> dict[str, Any] | None:
    if node is None:
        return None
    out = deepcopy(node)
    for key in ("price", "list_price"):
        if key in out and out[key] is not None:
            out[key] = policy.price_index(__import__("decimal").Decimal(str(out[key])))
    out["price_unit"] = "price_index"
    return out


class MaskingService:
    """单轮分析内的脱敏服务：按 (tool_name, source) 分派转换器并记录揭示表。"""

    def __init__(
        self,
        owner_id: uuid.UUID | None,
        session: Session | None = None,
        *,
        view_all: bool = False,
    ) -> None:
        self.owner_id = owner_id
        self.view_all = view_all
        self._session = session
        self._aliases = AliasStore(session, owner_id)
        self.reveals: list[RevealEntry] = []
        self._seen_alias: set[str] = set()

    def _alias(self, sku: str) -> str:
        alias = self._aliases.alias_for(sku)
        if alias not in self._seen_alias:
            self._seen_alias.add(alias)
            self.reveals.append(RevealEntry(kind="alias", alias=alias, sku=sku))
        return alias

    def resolve_alias(self, alias: str) -> str | None:
        return self._aliases.resolve(alias)

    def mask_payload(self, tool_name: str, payload: dict[str, Any]) -> dict[str, Any]:
        if "data" not in payload and not any(
            isinstance(v, dict) and "source" in v and "data" in v
            for v in payload.values()
        ):
            return payload
        try:
            out = dict(payload)
            if "data" in payload:
                out["data"] = self._mask_data(payload.get("source"), payload.get("data"))
            # 嵌套信封（query_inventory 的 history、query_product_sales 的 trend）
            for key, value in payload.items():
                if (
                    key != "data"
                    and isinstance(value, dict)
                    and "source" in value
                    and "data" in value
                ):
                    nested = dict(value)
                    nested["data"] = self._mask_data(value.get("source"), value.get("data"))
                    out[key] = nested
            return out
        except Exception:  # noqa: BLE001 - 脱敏失败不得回退泄露原值
            redacted = {"redacted": True, "note": "结果无法安全脱敏，已隐藏"}
            out = dict(payload)
            if "data" in payload:
                out["data"] = redacted
            for key, value in payload.items():
                if isinstance(value, dict) and "source" in value and "data" in value:
                    out[key] = {**value, "data": redacted}
            return out

    def _mask_data(self, source: Any, data: Any) -> Any:
        if source in ("products",):
            out = deepcopy(data)
            out["items"] = [self._mask_product(item) for item in out.get("items", [])]
            return out
        if source == "inventory.current":
            return self._mask_inventory_current(data)
        if source == "inventory.history":
            out = deepcopy(data)
            out["items"] = [self._mask_inventory_snapshot(item) for item in out.get("items", [])]
            return out
        if source in ("promotions", "promotions.product"):
            out = deepcopy(data)
            out["items"] = [self._mask_promotion(item) for item in out.get("items", [])]
            return out
        if source == "products.detail":
            return self._mask_product(data)
        if source in ("sales.aggregate", "sales.summary"):
            return _aggregate(data)
        if source == "sales.compare":
            out = deepcopy(data)
            for key in ("base_period", "current_period"):
                if key in out:
                    out[key] = _aggregate(out[key])
            for key in ("revenue_change", "units_change", "orders_change"):
                if key in out:
                    out[key] = _change(out[key])
            return out
        if source == "sales.trend":
            out = deepcopy(data)
            out["points"] = [
                {
                    "business_date": p.get("business_date"),
                    "revenue_index": policy.scale_index(
                        p.get("revenue"), policy.GMV_INDEX_BASE
                    ),
                    "units_index": policy.scale_index(
                        p.get("units_sold"), policy.UNITS_INDEX_BASE
                    ),
                    "order_count_index": policy.scale_index(
                        p.get("order_count"), policy.ORDERS_INDEX_BASE
                    ),
                }
                for p in out.get("points", [])
            ]
            out["unit_note"] = "金额与数量均为指数（GMV 1000 元 / 100 单 / 100 件 = 100）"
            return out
        if source == "sales.rank":
            out = deepcopy(data)
            for item in out.get("items", []):
                if item.get("sku"):
                    item["sku"] = self._alias(item["sku"])
                for src, dst, base in (
                    ("total_revenue", "gmv_index", policy.GMV_INDEX_BASE),
                    ("total_units_sold", "units_index", policy.UNITS_INDEX_BASE),
                    ("order_count", "orders_index", policy.ORDERS_INDEX_BASE),
                ):
                    if src in item:
                        item[dst] = policy.scale_index(item.pop(src), base)
            return out
        if source == "competitors.snapshots":
            out = deepcopy(data)
            out["items"] = [_price_point(item) for item in out.get("items", [])]
            return out
        if source == "competitors.price_change":
            out = deepcopy(data)
            out["base"] = _price_point(out.get("base"))
            out["current"] = _price_point(out.get("current"))
            if out.get("absolute_change") is not None:
                out["gap_index"] = policy.price_index(
                    __import__("decimal").Decimal(str(out.pop("absolute_change")))
                )
            else:
                out.pop("absolute_change", None)
                out["gap_index"] = None
            if out.get("pct_change") is not None:
                out["change_tier"] = policy.change_tier(
                    __import__("decimal").Decimal(str(out.pop("pct_change")))
                )
            else:
                out.pop("pct_change", None)
                out["change_tier"] = "unknown"
            return out
        if source == "computation.calculate_conversion_change":
            return _mask_conversion_change(data)
        if source == "computation.calculate_sales_change":
            return _mask_sales_change(data)
        if source == "computation.calculate_price_gap":
            return _mask_price_gap(data)
        if source == "computation.detect_sales_anomalies":
            return _mask_anomalies(data)
        if source == "sales.refund_rate":
            return self._mask_refund_rate(data)
        if source == "pricing.margin_cushion":
            return self._mask_margin_cushion(data)
        if source == "competitors.price_gap":
            out = deepcopy(data)
            if out.get("sku"):
                out["sku"] = self._alias(out["sku"])
            if out.get("own_price") is not None:
                out["own_price"] = policy.price_index(
                    __import__("decimal").Decimal(str(out["own_price"]))
                )
            for item in out.get("items", []):
                item["latest"] = _price_point(item.get("latest"))
                if item.get("gap_amount") is not None:
                    item["gap_index"] = policy.price_index(
                        __import__("decimal").Decimal(str(item.pop("gap_amount")))
                    )
                else:
                    item.pop("gap_amount", None)
                    item["gap_index"] = None
                if item.get("gap_pct") is not None:
                    item["change_tier"] = policy.change_tier(
                        __import__("decimal").Decimal(str(item.pop("gap_pct")))
                    )
                else:
                    item.pop("gap_pct", None)
                    item["change_tier"] = "unknown"
            return out
        return data

    def _mask_inventory_current(self, data: dict[str, Any]) -> dict[str, Any]:
        out = deepcopy(data)
        stock = out.pop("quantity_on_hand", None)
        out.pop("last_known_quantity", None)
        out["health_tier"] = self._inventory_tier(
            out.get("product_id"), stock, out.get("as_of")
        )
        return out

    def _mask_inventory_snapshot(self, item: dict[str, Any]) -> dict[str, Any]:
        out = deepcopy(item)
        stock = out.pop("quantity_on_hand", None)
        out["health_tier"] = self._inventory_tier(
            out.get("product_id"), stock, out.get("observed_at")
        )
        return out

    def _inventory_tier(self, product_id: Any, stock: int | None, anchor: Any) -> str:
        if stock is None:
            return policy.inventory_health_tier(None, stock=None)
        if stock == 0:
            return policy.inventory_health_tier(None, stock=0)
        avg = self._avg_daily_units(product_id, anchor)
        if avg is None or avg <= 0:
            return policy.inventory_health_tier(None, stock=stock)
        days_of_supply = Decimal(str(stock)) / avg
        return policy.inventory_health_tier(days_of_supply, stock=stock)

    def _avg_daily_units(self, product_id: Any, anchor: Any) -> Any:
        """以 anchor 为锚近 28 天日均销量；有效已知天数不足 7 → None。"""
        from datetime import date, datetime, timedelta, timezone

        if self._session is None or self.owner_id is None or not product_id:
            return None
        if anchor is None:
            anchor_date = datetime.now(timezone.utc).date()
        elif isinstance(anchor, datetime):
            anchor_date = (anchor if anchor.tzinfo else anchor.replace(tzinfo=timezone.utc)).date()
        elif isinstance(anchor, date):
            anchor_date = anchor
        else:
            try:
                parsed = datetime.fromisoformat(str(anchor).replace("Z", "+00:00"))
                anchor_date = (
                    parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
                ).date()
            except ValueError:
                return None
        start = anchor_date - timedelta(days=27)
        try:
            pid = uuid.UUID(str(product_id))
            conditions = [
                ProductDailyMetric.product_id == pid,
                ProductDailyMetric.metric_date >= start,
                ProductDailyMetric.metric_date <= anchor_date,
                ProductDailyMetric.units_sold.is_not(None),
            ]
            if not self.view_all:
                conditions.insert(0, ProductDailyMetric.owner_id == self.owner_id)
            rows = self._session.exec(
                select(ProductDailyMetric.units_sold).where(*conditions)
            ).all()
        except Exception:  # noqa: BLE001 - 读辅助失败按未知处理
            return None
        values = [v for v in rows if v is not None]
        if len(values) < 7:
            return None
        total = sum(int(v) for v in values)
        if total <= 0:
            return None
        return Decimal(str(total)) / Decimal(str(len(values)))

    def _mask_promotion(self, item: dict[str, Any]) -> dict[str, Any]:
        out = deepcopy(item)
        discount_value = out.pop("discount_value", None)
        out.pop("description", None)
        out["discount_tier"] = self._discount_tier(
            out.get("discount_type"), discount_value, out.get("id")
        )
        return out

    def _discount_tier(
        self, discount_type: Any, discount_value: Any, promotion_id: Any
    ) -> str:
        from decimal import Decimal as _D

        if discount_value is None:
            return "unknown"
        try:
            value = _D(str(discount_value))
        except Exception:  # noqa: BLE001
            return "unknown"
        if discount_type == "percent_off":
            # 折语义：85 = 85 折（付原价 85%），让利比例 = (100 - value) / 100
            if value <= 0 or value > 100:
                return "unknown"
            return policy.discount_tier((_D("100") - value) / _D("100"))
        if self._session is None or self.owner_id is None or promotion_id is None:
            return "unknown"
        prices = self._promotion_list_prices(promotion_id)
        if not prices:
            return "unknown"
        # 关联多个不同标价的商品时无法统一折算 → unknown
        distinct = {p for p in prices}
        if len(distinct) != 1:
            return "unknown"
        list_price = next(iter(distinct))
        if list_price is None or list_price <= 0:
            return "unknown"
        if discount_type == "amount_off":
            pct = value / list_price
        elif discount_type == "fixed_price":
            pct = (list_price - value) / list_price
        else:
            return "unknown"
        return policy.discount_tier(pct)

    def _promotion_list_prices(self, promotion_id: Any) -> list[Any]:
        from decimal import Decimal as _D

        if self._session is None or self.owner_id is None:
            return []
        try:
            promo_uuid = uuid.UUID(str(promotion_id))
            conditions = [PromotionProduct.promotion_id == promo_uuid]
            if not self.view_all:
                conditions += [
                    PromotionProduct.owner_id == self.owner_id,
                    Product.owner_id == self.owner_id,
                ]
            rows = self._session.exec(
                select(Product.list_price)
                .join(
                    PromotionProduct,
                    (PromotionProduct.product_id == Product.id)
                    & (PromotionProduct.owner_id == Product.owner_id),
                )
                .where(*conditions)
            ).all()
        except Exception:  # noqa: BLE001
            return []
        prices = []
        for price in rows:
            if price is None:
                prices.append(None)
            else:
                try:
                    prices.append(_D(str(price)))
                except Exception:  # noqa: BLE001
                    prices.append(None)
        return prices

    def _mask_refund_rate(self, data: dict[str, Any]) -> dict[str, Any]:
        out = deepcopy(data)
        rate = out.pop("refund_rate", None)
        previous = out.pop("previous_refund_rate", None)
        out.pop("refund_amount_total", None)
        out.pop("revenue_total", None)
        computed = out.get("status") == "computed"
        out["refund_tier"] = (
            policy.refund_tier(_dec(rate)) if computed else "unknown"
        )
        out["previous_refund_tier"] = (
            policy.refund_tier(_dec(previous)) if previous is not None else "unknown"
        )
        out["trend_tier"] = (
            policy.trend_tier(_dec(rate), _dec(previous)) if computed else "unknown"
        )
        self._record_evidence(
            evidence_id=(
                f"refund.{out.get('product_id')}.{out.get('date_from')}.{out.get('date_to')}"
            ),
            metric="refund_rate",
            value=rate,
            unit="ratio",
            currency=None,
            model_value=out["refund_tier"],
            model_unit="tier",
        )
        return out

    def _mask_margin_cushion(self, data: dict[str, Any]) -> dict[str, Any]:
        out = deepcopy(data)
        cushion = out.pop("cushion_rate", None)
        for key in ("list_price", "unit_cost", "total_fees"):
            out.pop(key, None)
        computed = out.get("status") == "computed"
        out["margin_tier"] = (
            policy.margin_tier(_dec(cushion)) if computed else "unknown"
        )
        self._record_evidence(
            evidence_id=f"margin.{out.get('product_id')}",
            metric="margin_cushion",
            value=cushion,
            unit="ratio",
            currency=None,
            model_value=out["margin_tier"],
            model_unit="tier",
        )
        return out

    def _record_evidence(
        self,
        *,
        evidence_id: str,
        metric: str,
        value: Any,
        unit: str | None,
        currency: str | None,
        model_value: str | None,
        model_unit: str | None,
    ) -> None:
        if value is None:
            return
        if any(r.kind == "evidence" and r.evidence_id == evidence_id for r in self.reveals):
            return
        self.reveals.append(
            RevealEntry(
                kind="evidence",
                evidence_id=evidence_id,
                metric=metric,
                value=str(value),
                unit=unit,
                currency=currency,
                model_value=model_value,
            )
        )

    def _mask_product(self, node: dict[str, Any]) -> dict[str, Any]:
        out = deepcopy(node)
        sku = out.get("sku")
        if isinstance(sku, str) and sku:
            out["sku"] = self._alias(sku)
        if out.get("list_price") is not None:
            out["list_price"] = policy.price_index(
                __import__("decimal").Decimal(str(out["list_price"]))
            )
        return out


# ---------------------------------------------------------------------------
# 计算类工具脱敏：保留结构/判定，去掉绝对值
# ---------------------------------------------------------------------------


def _dec(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except Exception:  # noqa: BLE001
        return None


def _mask_conversion_change(data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data, dict):
        return data
    status = data.get("status")
    rate = _dec(data.get("rate"))
    if status == "computed":
        tier = policy.change_tier(rate) if rate is not None else "unknown"
        if rate is None:
            direction = "unknown"
        elif rate > 0:
            direction = "up"
        elif rate < 0:
            direction = "down"
        else:
            direction = "flat"
    else:
        tier = "unknown"
        direction = "unknown"
    return {
        "product_id": data.get("product_id"),
        "status": status,
        "reason": data.get("reason"),
        "change_tier": tier,
        "direction": direction,
        "definition": data.get("definition"),
        "limitations": data.get("limitations"),
    }


def _mask_change_metric(node: dict[str, Any]) -> dict[str, Any]:
    out = {
        "metric": node.get("metric"),
        "unit": node.get("unit"),
        "currency": node.get("currency"),
        "status": node.get("status"),
        "reason": node.get("reason"),
        "definition": node.get("definition"),
    }
    rate = node.get("rate")
    out["change_tier"] = (
        policy.change_tier(_dec(rate)) if node.get("status") == "computed" else "unknown"
    )
    if node.get("status") == "not_computable":
        out["change_tier"] = "unknown"
    return out


def _mask_sales_change(data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data, dict):
        return data
    out = deepcopy(data)
    metrics = {
        "revenue": out.get("revenue_change") or {},
        "units": out.get("units_change") or {},
        "orders": out.get("orders_change") or {},
    }
    bases = (
        ("revenue", "revenue_index", policy.GMV_INDEX_BASE),
        ("units", "units_index", policy.UNITS_INDEX_BASE),
        ("orders", "orders_index", policy.ORDERS_INDEX_BASE),
    )
    for period_key, value_key in (("base", "base"), ("current", "current")):
        period = dict(out.get(period_key) or {})
        for metric_key, index_key, base in bases:
            metric_node = metrics[metric_key]
            period[index_key] = policy.scale_index(
                _dec(metric_node.get(value_key)), base
            )
        out[period_key] = period
    for key, metric_key in (
        ("revenue_change", "revenue"),
        ("units_change", "units"),
        ("orders_change", "orders"),
    ):
        if key in out:
            out[key] = _mask_change_metric(out[key])
    return out


def _mask_price_gap(data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data, dict):
        return data
    out = deepcopy(data)
    if "own_price" in out:
        out["own_price_index"] = policy.price_index(_dec(out.pop("own_price")))
    items = []
    for raw in out.get("items") or []:
        item = deepcopy(raw)
        if "competitor_price" in item:
            item["competitor_price_index"] = policy.price_index(
                _dec(item.pop("competitor_price"))
            )
        if "gap_amount" in item:
            item["gap_index"] = policy.price_index(_dec(item.pop("gap_amount")))
        if "gap_pct" in item:
            item["change_tier"] = policy.change_tier(_dec(item.pop("gap_pct")))
        else:
            item["change_tier"] = "unknown"
        items.append(item)
    out["items"] = items
    summary = dict(out.get("summary") or {})
    if "average_gap_pct" in summary:
        summary["average_change_tier"] = policy.change_tier(
            _dec(summary.pop("average_gap_pct"))
        )
    else:
        summary["average_change_tier"] = "unknown"
    out["summary"] = summary
    return out


def _mask_anomalies(data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data, dict):
        return data
    out = deepcopy(data)
    metric = out.get("metric")
    if metric == "revenue":
        base = policy.GMV_INDEX_BASE
    elif metric == "units_sold":
        base = policy.UNITS_INDEX_BASE
    else:
        base = policy.ORDERS_INDEX_BASE
    anomalies = []
    for raw in out.get("anomalies") or []:
        item = deepcopy(raw)
        for src, dst in (
            ("value", "value_index"),
            ("baseline", "baseline_index"),
            ("mad", "mad_index"),
        ):
            if src in item:
                item[dst] = policy.scale_index(_dec(item.pop(src)), base)
        # rule 文本含原始偏离绝对值，改为不含数值的固定描述
        if "rule" in item:
            item["rule"] = (
                "modified z-score crosses threshold; see score and thresholds"
            )
        anomalies.append(item)
    out["anomalies"] = anomalies
    return out
