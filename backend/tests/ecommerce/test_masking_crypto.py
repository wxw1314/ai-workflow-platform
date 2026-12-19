"""脱敏加密原语、SKU 别名映射表与揭示表测试。"""

import uuid

from sqlmodel import Session

from app.domains.analysis.masking import (
    AliasStore,
    derive_owner_keys,
    open_sealed,
    save_turn_reveal,
    load_turn_reveals,
    seal,
    sku_alias,
)
from app.models import User


def _owner(db: Session) -> User:
    user = User(
        email=f"mask-{uuid.uuid4().hex[:8]}@test.local",
        hashed_password="x",
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def test_alias_stable_and_tenant_scoped() -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    assert sku_alias(a, "SKU-1") == sku_alias(a, "SKU-1")
    assert sku_alias(a, "SKU-1") != sku_alias(b, "SKU-1")
    assert sku_alias(a, "SKU-1").startswith("s_")
    assert len(sku_alias(a, "SKU-1")) == 10


def test_seal_roundtrip_hides_plaintext() -> None:
    _hmac_key, enc_key = derive_owner_keys(uuid.uuid4(), secret="test-secret")
    token = seal(enc_key, {"sku": "SKU-SECRET"})
    assert b"SKU-SECRET" not in token
    assert open_sealed(enc_key, token) == {"sku": "SKU-SECRET"}


def test_alias_store_roundtrip_and_resolve(db: Session) -> None:
    owner = _owner(db)
    store = AliasStore(db, owner.id)
    alias = store.alias_for("SKU-REAL")
    assert alias == store.alias_for("SKU-REAL")
    assert store.resolve(alias) == "SKU-REAL"
    assert store.resolve("s_00000000") is None


def test_turn_reveal_roundtrip(db: Session) -> None:
    owner = _owner(db)
    thread_id = f"analysis-{uuid.uuid4().hex}"
    save_turn_reveal(
        db,
        owner.id,
        thread_id,
        1,
        [{"source": "sales.aggregate", "data": {"total_revenue": "28.00"}}],
        [{"kind": "alias", "alias": "s_abcdef12", "sku": "SKU-REAL"}],
    )
    rows = load_turn_reveals(db, owner.id, thread_id)
    assert len(rows) == 1
    assert rows[0].turn_seq == 1
    assert rows[0].raw_payloads[0]["data"]["total_revenue"] == "28.00"
    assert rows[0].reveals[0]["sku"] == "SKU-REAL"
