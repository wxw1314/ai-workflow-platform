"""定价试算的认证、商品归属和缺失成本契约。"""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlmodel import Session

from app.core.config import settings
from app.models_ecommerce import PricingFeeConfig, ProductCost

API = settings.API_V1_STR


def test_preview_uses_owned_product_and_reports_missing_cost(
    client: TestClient,
    db: Session,
    superuser_token_headers: dict[str, str],
    normal_user_token_headers: dict[str, str],
) -> None:
    created = client.post(
        f"{API}/products/",
        headers=normal_user_token_headers,
        json={
            "sku": f"ec054-{uuid.uuid4()}",
            "platform": "taobao",
            "title": "定价试算商品",
            "list_price": "99.00",
            "currency": "CNY",
        },
    )
    assert created.status_code == 201
    url = f"{API}/pricing/products/{created.json()['id']}/preview"
    body = {"candidate_prices": ["100.00", "132.00"], "min_margin_percent": "15"}

    # 超级用户可只读试算其他租户的商品，结果与商品所有者一致。
    superuser_preview = client.post(url, headers=superuser_token_headers, json=body)
    assert superuser_preview.status_code == 200
    response = client.post(url, headers=normal_user_token_headers, json=body)
    assert response.status_code == 200
    superuser_result = superuser_preview.json()
    owner_result = response.json()
    superuser_result.pop("calculated_at")
    owner_result.pop("calculated_at")
    assert superuser_result == owner_result
    result = response.json()
    assert result["current_price"] == "99.00"
    assert result["product_updated_at"]
    assert result["min_margin_rate_applied"] == "0.15"
    assert [row["status"] for row in result["scenarios"]] == ["not_computable"] * 2
    assert result["scenarios"][0]["gross_profit"] is None

    for prices in ([], ["0"], ["1.001"], ["1"] * 11):
        assert (
            client.post(
                url,
                headers=normal_user_token_headers,
                json={"candidate_prices": prices},
            ).status_code
            == 422
        )

    # 试算采用数据库生效版本和费用，候选价分别落在毛利底线两侧。
    product_id = uuid.UUID(created.json()["id"])
    owner_id = uuid.UUID(created.json()["owner_id"])
    effective_from = datetime.now(UTC) - timedelta(days=1)
    db.add(
        ProductCost(
            product_id=product_id,
            owner_id=owner_id,
            unit_cost=Decimal("100"),
            currency="CNY",
            effective_from=effective_from,
        )
    )
    db.add(
        PricingFeeConfig(
            product_id=product_id,
            owner_id=owner_id,
            fee_type="shipping",
            fixed_amount=Decimal("8"),
            fee_currency="CNY",
            source_note="每单固定运费",
            effective_from=effective_from,
        )
    )
    db.commit()

    computed = client.post(url, headers=normal_user_token_headers, json=body)
    assert computed.status_code == 200
    assert computed.json()["cost_effective_from"]
    assert computed.json()["fee_caliber"] == ["shipping: 每单固定运费"]
    low, high = computed.json()["scenarios"]
    assert (low["status"], low["gross_profit"]) == ("infeasible", "-8.00")
    assert (high["status"], high["gross_profit"]) == ("computed", "24.00")

    # 零和百分之百均是合法底线，分别保留并应用于每个候选价。
    for percent, expected in (
        ("0", {"computed", "infeasible"}),
        ("100", {"infeasible"}),
    ):
        boundary = client.post(
            url,
            headers=normal_user_token_headers,
            json=body | {"min_margin_percent": percent},
        )
        assert boundary.status_code == 200
        assert {
            scenario["status"] for scenario in boundary.json()["scenarios"]
        } == expected

    # 小额售价和高成本的组合仍应返回可复算的负毛利率。
    low_price = client.post(
        url,
        headers=normal_user_token_headers,
        json={"candidate_prices": ["0.01"]},
    )
    assert low_price.status_code == 200
    assert low_price.json()["scenarios"][0]["gross_margin_rate"] == "-10799.0000"
