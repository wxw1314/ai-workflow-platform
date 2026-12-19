# 经营分析 Agent 敏感数据脱敏与反脱敏实施计划

> **给执行者：** 按任务顺序逐项执行；每个任务先写失败测试，再实现到通过。项目规范禁止 AI 自行 commit，所有改动保持未提交状态，由用户检查。开始前阅读 `AGENTS.md` 与 `docs/superpowers/specs/2026-12-17-analysis-masking-design.md`。

**Goal:** 让经营分析 Agent 在 LLM 上下文里只看到 SKU 别名、指数和档位，模型输出回到用户时由服务端回填真实 SKU 与真实数值，并补齐退款率、毛利安全垫两个指标工具。

**Architecture:** 在 `ToolCallGuard._invoke()` 保留裁剪后、脱敏前的完整 payload；按 `(tool_name, source)` 分派到 `masking.MaskingService.mask_payload()` 生成模型可见版本，同时把本轮揭示表（别名→SKU、证据→真实值）记录在 guard 上。报告证据从原始 payload 重建，报告指标和正文由服务端水合。新表加密保存别名映射与每轮揭示表，供历史回看；流式 token 做增量别名替换。

**Tech Stack:** FastAPI、SQLModel、Alembic、Pydantic v2、LangChain/LangGraph、`cryptography`（AESGCM + HKDF）。

**Spec:** `docs/superpowers/specs/2026-12-17-analysis-masking-design.md`

## Global Constraints

- 不 commit、不 push、不建 PR（`AGENTS.md`）；每个任务结束只跑测试并汇报。
- 缺数据返回 `unknown`，不补 0。
- 现有 REST API 响应结构不变；商品标题、竞品名称、仓库名称、竞品评分/评价数不脱敏。
- 密钥、`.env`、API Key 不读取、不输出、不写日志、不落测试。
- 只读工具模块静态检查继续通过：`agent_tools.py`、`computation_tools.py` 不得出现 `.commit(`、`.add(`、`.execute(`、`text(` 等；持久化写操作放在 `masking.py`。
- 所有新查询带 `owner_id` 过滤；跨租户仍返回 `not_found`。
- 迁移挂在当前 head `655acfd1f343`，必须含完整 `downgrade()`。
- 现有测试不得删除；断言旧行为的测试改为断言新契约。
- 测试命令在 `backend/` 下执行：`uv run pytest tests/ecommerce/... -q`。

## Review Focus

1. **同一 SKU 跨轮/跨租户的别名**：同租户同 SKU 必须稳定得到同一别名，不同租户必须不同；别名作为 `query_products(sku=...)` 入参时必须解析回真实 SKU。
2. **流式输出里的别名**：模型 token 恰好切在 `s_9c2f` 中间时，前端不能看到半截别名，也不能丢字。
3. **计算工具重复调用**：同一计算工具用不同入参调用第二次，必须返回第二次的结果，不能命中第一次缓存。
4. **转化率指数运算**：模型用脱敏后的访客指数和订单指数直接相除，不得产生错误档位；转化率变化只能由服务端用原始值计算。
5. **缺数据的档位**：无成本、无标价、无库存快照、`refund_amount` 为 NULL 或负值、无销量时，档位必须是 `unknown` 或按口径说明处理，不能变成 `normal`/`none`/`healthy`。

---

### Task 1: 脱敏策略与档位纯函数

**Files:**
- Create: `backend/app/domains/analysis/masking_policy.py`
- Test: `backend/tests/ecommerce/test_masking_policy.py`

**Interfaces:**
- Produces:
  - 常量 `PRICE_INDEX_BASE = Decimal("88")`、`GMV_INDEX_BASE = Decimal("1000")`、`ORDERS_INDEX_BASE = Decimal("100")`、`UNITS_INDEX_BASE = Decimal("100")`、`VISITS_INDEX_BASE = Decimal("1000")`
  - `price_index(value: Decimal | None) -> str | None`
  - `scale_index(value: Decimal | int | None, base: Decimal) -> str | None`（`value / base * 100`，`ROUND_HALF_UP` 两位小数；None → None）
  - `change_tier(rate: Decimal | None) -> str`：`unknown` / `base_zero` / `drop_over_20` / `drop_5_to_20` / `flat` / `rise_5_to_20` / `rise_over_20`（|rate|<0.05 为 flat，阈值含边界：≥0.20 为 over_20）
  - `refund_tier(rate: Decimal | None) -> str`：`unknown` / `none`（=0）/ `low`（<3%）/ `medium`（3%–8%）/ `high`（>8%）
  - `trend_tier(current: Decimal | None, previous: Decimal | None, *, flat_band: Decimal = Decimal("0.005")) -> str`：`unknown` / `up` / `down` / `flat`（任一侧 None → unknown）
  - `margin_tier(cushion: Decimal | None) -> str`：`unknown` / `negative`（<0）/ `thin`（0–10%）/ `normal`（10%–30%）/ `healthy`（≥30%）
  - `inventory_health_tier(days_of_supply: Decimal | None, *, stock: int | None) -> str`：stock 为 None → `unknown`；stock==0 → `out_of_stock`；days 为 None → `unknown`；<3 → `critical`；<7 → `low`；<30 → `healthy`；否则 `overstock`
  - `discount_tier(discount_pct: Decimal | None) -> str`：`unknown` / `none` / `light`（<10%）/ `medium`（10%–30%）/ `deep`（≥30%）
  - `SKU_ALIAS_PATTERN = re.compile(r"s_[0-9a-f]{8,32}")`

- [ ] **Step 1: 写失败测试**

```python
from decimal import Decimal
from app.domains.analysis import masking_policy as p

def test_price_and_scale_index():
    assert p.price_index(Decimal("88")) == "100.00"
    assert p.price_index(None) is None
    assert p.scale_index(Decimal("2000"), p.GMV_INDEX_BASE) == "200.00"
    assert p.scale_index(None, p.GMV_INDEX_BASE) is None

def test_change_tier_boundaries():
    assert p.change_tier(None) == "unknown"
    assert p.change_tier(Decimal("0")) == "base_zero"
    assert p.change_tier(Decimal("-0.20")) == "drop_over_20"
    assert p.change_tier(Decimal("-0.05")) == "drop_5_to_20"
    assert p.change_tier(Decimal("0.049")) == "flat"
    assert p.change_tier(Decimal("0.20")) == "rise_over_20"

def test_refund_margin_inventory_discount_tiers():
    assert p.refund_tier(None) == "unknown"
    assert p.refund_tier(Decimal("0")) == "none"
    assert p.refund_tier(Decimal("0.05")) == "medium"
    assert p.refund_tier(Decimal("0.10")) == "high"
    assert p.trend_tier(Decimal("0.10"), None) == "unknown"
    assert p.trend_tier(Decimal("0.105"), Decimal("0.10")) == "flat"
    assert p.margin_tier(Decimal("-0.01")) == "negative"
    assert p.margin_tier(Decimal("0.35")) == "healthy"
    assert p.inventory_health_tier(None, stock=None) == "unknown"
    assert p.inventory_health_tier(Decimal("2"), stock=0) == "out_of_stock"
    assert p.inventory_health_tier(None, stock=5) == "unknown"
    assert p.inventory_health_tier(Decimal("2"), stock=5) == "critical"
    assert p.inventory_health_tier(Decimal("5"), stock=5) == "low"
    assert p.inventory_health_tier(Decimal("10"), stock=5) == "healthy"
    assert p.inventory_health_tier(Decimal("40"), stock=5) == "overstock"
    assert p.discount_tier(None) == "unknown"
    assert p.discount_tier(Decimal("0.05")) == "light"
    assert p.discount_tier(Decimal("0.35")) == "deep"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `uv run pytest tests/ecommerce/test_masking_policy.py -q`  
Expected: FAIL（模块不存在）

- [ ] **Step 3: 实现 `masking_policy.py`**

按 Interfaces 签名实现纯函数；`change_tier` 的 `base_zero` 单独作为 `rate is None` 时的显式状态，或由调用方在变化率不可计算时传 None 处理（测试按上面断言：`None`→`unknown`，0→`base_zero`）。

- [ ] **Step 4: 运行测试确认通过**

Run: `uv run pytest tests/ecommerce/test_masking_policy.py -q`  
Expected: PASS

---

### Task 2: 加密原语、别名映射表与揭示表

**Files:**
- Create: `backend/app/domains/analysis/masking.py`
- Create: `backend/app/domains/analysis/masking_models.py`
- Modify: `backend/app/models.py`（末尾 import `app.models_analysis_masking` 或直接在 `masking_models.py` 被 import）
- Create: `backend/app/alembic/versions/<new>_analysis_masking_tables.py`
- Modify: `backend/pyproject.toml`（`uv add cryptography`）
- Test: `backend/tests/ecommerce/test_masking_crypto.py`

**Interfaces:**
- `analysis_sku_aliases`：`id UUID PK`、`owner_id UUID FK user.id ON DELETE CASCADE`、`alias String(40)`、`sku_ciphertext LargeBinary`、`sku_hmac String(64)`、`created_at`；唯一 `(owner_id, alias)`、`(owner_id, sku_hmac)`。
- `analysis_turn_reveals`：`id UUID PK`、`owner_id UUID FK user.id ON DELETE CASCADE`、`thread_id String(128)`、`turn_seq Integer`、`payload_ciphertext LargeBinary`、`created_at`；唯一 `(thread_id, turn_seq)`。
- `derive_owner_keys(owner_id: UUID | None, *, secret: str | None = None) -> tuple[bytes, bytes]`：`HKDF(SHA256, length=64, salt=owner_id.bytes if owner_id else b"", info=b"analysis-masking")`，前 32 字节 HMAC 键，后 32 字节 AES 键。
- `seal(key: bytes, data: dict) -> bytes` / `open_sealed(key: bytes, token: bytes) -> dict`：AES-256-GCM，nonce(12) + ciphertext + tag。
- `sku_alias(owner_id: UUID | None, sku: str) -> str`：`"s_" + hmac_sha256(hmac_key, sku.encode()).hexdigest()[:8]`。
- `class AliasStore`：`__init__(session, owner_id)`；`alias_for(sku) -> str`（计算后按需插入，碰撞且不同 SKU 时把长度扩到 12/16 重新计算）；`resolve(alias) -> str | None`（解密查表）。
- `RevealEntry` dataclass：`kind: Literal["alias","evidence"]`、`alias: str | None`、`sku: str | None`、`evidence_id: str | None`、`metric: str | None`、`value: str | None`、`unit: str | None`、`currency: str | None`、`model_value: str | None`。
- `save_turn_reveal(session, owner_id, thread_id, turn_seq, raw_payloads, reveals) -> None`；`load_turn_reveals(session, owner_id, thread_id) -> list[TurnReveal]`（按 turn_seq 升序，解密后返回 `raw_payloads` 与 `reveals`）。

- [ ] **Step 1: 写失败测试**（覆盖：同租户同 SKU 别名稳定、不同租户别名不同、AES 往返、密文不含明文 SKU、`AliasStore` 幂等插入与 `resolve`、揭示表保存/读取）

```python
def test_alias_stable_and_tenant_scoped():
    a, b = uuid.uuid4(), uuid.uuid4()
    assert sku_alias(a, "SKU-1") == sku_alias(a, "SKU-1")
    assert sku_alias(a, "SKU-1") != sku_alias(b, "SKU-1")
    assert sku_alias(a, "SKU-1").startswith("s_")

def test_seal_roundtrip_hides_plaintext():
    hmac_key, enc_key = derive_owner_keys(uuid.uuid4(), secret="test-secret")
    token = seal(enc_key, {"sku": "SKU-SECRET"})
    assert b"SKU-SECRET" not in token
    assert open_sealed(enc_key, token) == {"sku": "SKU-SECRET"}
```

- [ ] **Step 2: 运行测试确认失败** → FAIL（模块不存在）
- [ ] **Step 3: `uv add cryptography` 并实现 `masking.py` 加密/别名/存储、`masking_models.py`、迁移（手写，`down_revision='655acfd1f343'`，upgrade 建两表两唯一索引，downgrade 删除）**
- [ ] **Step 4: 运行 `uv run alembic upgrade head` 与测试确认通过**
- [ ] **Step 5: 运行 `uv run alembic downgrade -1` 再 `upgrade head` 往返验证**

---

### Task 3: MaskingService 与 ToolCallGuard 接入（核心查询工具）

**Files:**
- Modify: `backend/app/domains/analysis/masking.py`
- Modify: `backend/app/domains/analysis/agent_tools.py:95-112`（`ToolCallRecord` 增加 `raw_payload`）、`:192-404`（Guard 接入）、`:430-496`（`_mask_for_llm` 改为委托或保留为兼容）
- Modify: `backend/tests/ecommerce/test_agent_tools.py`
- Modify: `backend/tests/ecommerce/test_report_pipeline.py`
- Test: `backend/tests/ecommerce/test_masking_service.py`

**Interfaces:**
- `class MaskingService`：`__init__(owner_id: UUID | None, session: Session | None = None)`；属性 `reveals: list[RevealEntry]`；`resolve_alias(alias: str) -> str | None`；`mask_payload(tool_name: str, fit_payload: dict) -> dict`。
- Guard：`ToolCallGuard.__init__(..., masking: MaskingService | None = None)`；新增 `bind_masking(masking)`；`ToolCallRecord.raw_payload: dict | None`（裁剪后、脱敏前的完整 payload）；`guard.reveals` 指向 masking.reveals。`build_analysis_tools` 中若 `guard` 未绑定则 `guard.bind_masking(MaskingService(context.owner_id, session))`。
- 脱敏规则（按 `(tool_name, source)`，`data` 子树内）：

| source | 模型可见 `data` |
|---|---|
| `products` / `products.detail` | 保留 id/sku 以外的字段；`sku` → 别名；`list_price` → `price_index` |
| `sales.aggregate` / `sales.compare` 的 period | 保留 product_id/date_from/date_to/days_in_range/days_with_orders/currency/is_demo/missing_note；`total_revenue`→`gmv_index`、`total_units_sold`→`units_index`、`order_count`→`orders_index`；增加 `unit_note="金额/数量均为指数，100 为基准"` |
| `sales.compare` 变化项 | `revenue_change`→`{"status","change_tier"}`、`units_change`、`orders_change` 同理；不传 `value`/`base`/`current` |
| `sales.trend` points | `business_date` + `revenue_index`/`units_index`/`order_count_index` |
| `sales.rank` items | `product_id`/`sku`(别名)/`title`/`platform`/`currency` + 三个 index |
| `competitors.snapshots` | `price`/`list_price` → `price_index` |
| `competitors.price_change` | base/current 的 price/list_price → index；`absolute_change`→`gap_index`；`pct_change`→`change_tier` |
| `competitors.price_gap` | `sku`→别名；`own_price`→index；items 的 `latest` 转 index，`gap_amount`→`gap_index`，`gap_pct`→`change_tier` |
| `sales.summary` | 同 `sales.aggregate` 的字段映射 |

每个别名在 `reveals` 追加一条 `RevealEntry(kind="alias", alias, sku)`；每条 evidence 由现有 `evidence_ids_for_tool(tool_name, raw_payload)` 推导后，为每条 evidence 记录真实值（从原始 payload 取对应字段，映射见 Task 6）。

- [ ] **Step 1: 写失败测试**：调用 `query_products` 后，模型结果里 `sku` 匹配 `SKU_ALIAS_PATTERN` 且不等于 "RAW-1"，`raw_data` 仍含真实 SKU 与 176；`query_product_sales` 的模型结果含 `gmv_index` 不含 `total_revenue`；`guard.reveals` 包含别名→SKU。
- [ ] **Step 2: 运行确认失败**
- [ ] **Step 3: 实现 MaskingService？** 本轮仅实现上述表格的 `products`、`sales.aggregate/compare/trend/rank`、`competitors.*` 与 Guard 接入；`inventory/promotions` 由 Task 4 补。
- [ ] **Step 4: 更新受影响的既有测试**

`test_agent_tools.py` 中把断言真实 SKU/金额的断言改为：模型结果断言别名与指数，`raw_data` 断言真实值；`test_report_pipeline.py` 的 `TestMaskingBoundary` 改为断言新契约（`total_revenue`→`gmv_index`、`price`→`price_index`）。

- [ ] **Step 5: 运行 `uv run pytest tests/ecommerce/test_masking_service.py tests/ecommerce/test_agent_tools.py tests/ecommerce/test_report_pipeline.py -q`**

---

### Task 4: 补库存健康度与促销折扣脱敏

**Files:**
- Modify: `backend/app/domains/analysis/masking.py`
- Modify: `backend/app/domains/analysis/query_service.py`（如需补库存/促销查询只读取数辅助）
- Test: `backend/tests/ecommerce/test_masking_service.py`

**Interfaces:**
- `inventory.current`：`data` 保留 product_id/as_of/status/observed_at/collection_delay_seconds/delay_status；去掉 `quantity_on_hand`、`last_known_quantity`；新增 `health_tier: str`（用 `query_service.inventory_current` 的数量 + 以 `as_of` 为锚近 28 天日均销量，销量取 `product_daily_metrics.units_sold` 已知日的合计/已知天数；无销量或已知天数不足 7 → days_of_supply=None → tier 由 `inventory_health_tier` 判定）。
- `inventory.history`：每条保留 id/product_id/observed_at/collected_at/delay_status/source_type/is_demo；去掉 `quantity_on_hand`；新增 `health_tier`（锚点用该条 `observed_at`）。
- `promotions` / `promotions.product`：保留 id/name/status/discount_type/starts_at/ends_at/time_state/currency/product_count/overlaps/product_ids/data_warnings；去掉 `discount_value`、`description`；新增 `discount_tier`：`percent_off` 折扣率 = (100 - discount_value)/100；`fixed_amount` 用商品标价（来自 `products.list_price`）算 discount_value/list_price，无标价 → `unknown`。

- [ ] **Step 1: 写失败测试**：库存为 0 → `out_of_stock`；无快照 → `unknown`；`percent_off=15`（85 折）→ `light`；`fixed_amount` 无标价 → `unknown`；促销结果不含 `discount_value`。
- [ ] **Step 2: 运行确认失败**
- [ ] **Step 3: 实现**
- [ ] **Step 4: 运行 `uv run pytest tests/ecommerce/test_masking_service.py -q` 通过**

---

### Task 5: 计算工具修复缓存键、统一信封与脱敏

**Files:**
- Modify: `backend/app/domains/analysis/computation_tools.py`
- Modify: `backend/app/domains/analysis/masking.py`
- Modify: `backend/tests/ecommerce/test_analysis_agent_service.py`
- Test: `backend/tests/ecommerce/test_computation_tools_masking.py`

**Interfaces:**
- `_guard_invoke(guard, name, arguments, operation)` 改为接收真实 arguments dict 并传给 `guard.invoke(name, arguments, ...)`（不再传 `{}`）。
- 计算工具 `operation()` 返回统一信封：`{"source": "computation.<tool_name>", "data": result.model_dump(mode="json")}`。
- MaskingService 增加 `computation.*` 分支：
  - `computation.calculate_sales_change`：两期 `revenue/units_sold/order_count` → 各自 index（用相同基数，缩放后变化率不变）；`*_change.rate` → `change_tier`（`rate` 为 None → `unknown`）；`absolute_change` → 指数差字符串（用 `scale_index(base)` 后的差值，或直接 `rate` 档位，不传真实金额）；保留 status/reason/definition/limitations。
  - `computation.calculate_conversion_change`：见 Task 6（改为服务端计算后只返回档位；本任务先完成信封和其余工具）。
  - `computation.calculate_price_gap`：`own_price` / `competitor_price` / `gap_amount` → price index；`gap_pct` → `change_tier`；`average_gap_pct` → `change_tier`；保留 counts/status/reason。
  - `computation.detect_sales_anomalies`：`value`/`baseline` → index（同一基数，z 分数不变）；保留 `score`、`direction`、`date`、`reason`、阈值；`mad` → index。
- `evidence_ids_for_tool` 对 `calculate_*` 仍返回 `[]`（保持现有测试）。

- [ ] **Step 1: 写失败测试**

```python
def test_second_call_with_different_arguments_not_cached():
    guard = ToolCallGuard()
    tools = {t.name: t for t in build_computation_tools(guard=guard)}
    base = {...}; current_a = {...revenue 120...}; current_b = {...revenue 150...}
    r1 = json.loads(tools["calculate_sales_change"].invoke({"base_json": json.dumps(base), "current_json": json.dumps(current_a)}))
    r2 = json.loads(tools["calculate_sales_change"].invoke({"base_json": json.dumps(base), "current_json": json.dumps(current_b)}))
    assert r1["data"]["revenue_change"]["rate"] != r2["data"]["revenue_change"]["rate"]

def test_computation_results_masked():
    # 结果含 source=computation.calculate_sales_change 与 data；不出现绝对金额，rate 变成 change_tier
```

- [ ] **Step 2: 运行确认失败**
- [ ] **Step 3: 实现；更新 `test_analysis_agent_service.py` 中展开在顶层的断言为 `result["data"][...]`**
- [ ] **Step 4: 运行 `uv run pytest tests/ecommerce/test_computation_tools_masking.py tests/ecommerce/test_analysis_agent_service.py -q`**

---

### Task 6: 转化率变化改服务端计算

**Files:**
- Modify: `backend/app/domains/analysis/computation_service.py`
- Modify: `backend/app/domains/analysis/computation_tools.py`
- Modify: `backend/app/domains/analysis/agent_tools.py`（`compare_sales_periods` 可附带 conversion 档位，或新工具）
- Test: `backend/tests/ecommerce/test_computation_tools_masking.py`

**Interfaces:**
- `calculate_conversion_change` 工具参数改为 `product_id`、`base_date_from`、`base_date_to`、`current_date_from`、`current_date_to`（与 `compare_sales_periods` 一致）；工具内部用 `query_service.sales_aggregate` 取两期原始数据（含 `visits`，通过 `query_service.daily_metrics`/`sales.summary` 补齐），调用 `computation_service.calculate_conversion_change`，返回 `{"source":"computation.calculate_conversion_change","data":{"status","change_tier","direction"}}`；不返回真实 rate 数值。
- 若任一期的 `visits` 缺失 → `status="not_computable"`、`change_tier="unknown"`，附 `reason`。
- 模型不再传入指数 JSON。

- [ ] **Step 1: 写失败测试**：构造两期 `visits` 与 `orders`，断言工具返回 `change_tier` 与真实计算方向；断言用错误基数直接相除不会出现错误档位（由服务端计算保证）。
- [ ] **Step 2: 运行确认失败**
- [ ] **Step 3: 实现；同时把 `computation_service` 中该函数移出脱敏链路（仅内部调用）**
- [ ] **Step 4: 运行测试**

---

### Task 7: 报告证据从原始 payload 重建，指标与正文水合

**Files:**
- Modify: `backend/app/domains/analysis/report_evidence.py`
- Modify: `backend/app/domains/analysis/report_parsing.py`
- Modify: `backend/app/domains/analysis/agent_tools.py`（Guard 记录 `raw_payload`）
- Modify: `backend/app/domains/analysis/analysis_agent_service.py`（`_finalize_report` 传 records / reveals）
- Test: `backend/tests/ecommerce/test_report_evidence.py`
- Test: `backend/tests/ecommerce/test_report_pipeline.py`

**Interfaces:**
- `build_report_evidence(messages, *, records=None, reveals=None)`：`records` 中 `record.raw_payload` 优先于 `ToolMessage.content`；`ToolMessage` 路径保留（兼容旧测试/旧历史）。
- `finalize_report(..., reveals=None)`：证据重建后用 `hydrate_report_text(text, alias_map)` 替换正文中 `SKU_ALIAS_PATTERN` 为真实 SKU；指标核对：模型指标带 `evidence_id` 且解析到证据项时，指标 `value/unit/currency` 用证据项真实值覆盖（比较时允许模型值是 `model_value`，即脱敏工具结果中的指数/档位字符串）；无 `evidence_id` 的指标仍需精确匹配证据，否则按现有规则丢弃。
- `report_parsing.py`：`_METRIC_ALIASES` 增加 `"退款率": "refund_rate"`、`"毛利安全垫": "margin_cushion"`；`_UNIT_BY_METRIC` 增加 `ratio`；`_UNIT_ALIASES` 增加 `"比率": "ratio"`。
- `evidence_schemas.py` 的 `EvidenceItem` 支持 `unit="ratio"`（当前是自由字符串，无需改校验）。

- [ ] **Step 1: 写失败测试**：用 `records=[ToolCallRecord(tool="query_product_sales", raw_payload=原始payload, status="ok")]` 调用 `finalize_report`，草稿里指标 value 为指数字符串、带 evidence_id → 最终报告指标 value 为真实值；正文里 `s_xxxxxxxx` → 真实 SKU。
- [ ] **Step 2: 运行确认失败**
- [ ] **Step 3: 实现**
- [ ] **Step 4: 更新 `test_report_evidence.py`/`test_report_pipeline.py` 旧断言**
- [ ] **Step 5: 运行测试**

---

### Task 8: 新增退款率与毛利安全垫查询、证据与工具

**Files:**
- Modify: `backend/app/domains/analysis/query_service.py`
- Modify: `backend/app/domains/analysis/agent_tools.py`
- Modify: `backend/app/domains/analysis/report_evidence.py`
- Modify: `backend/app/domains/analysis/evidence_schemas.py`
- Modify: `backend/app/domains/analysis/masking.py`
- Test: `backend/tests/ecommerce/test_refund_margin_tools.py`

**Interfaces:**
- `query_service.refund_rate(session, context, *, product_id, date_from, date_to) -> QueryValue`：source `"sales.refund_rate"`；data 字段：`product_id, date_from, date_to, currency, status("computed"|"not_computable"), refund_amount_total, revenue_total, refund_rate, previous_refund_rate, coverage_days, days_in_range, definition`。口径：按币种分组；仅统计 `revenue` 与 `refund_amount` 均非 NULL 的日期；`refund_amount_total` 为原值合计（含负值）；`revenue_total == 0` 或 `coverage_days == 0` → not_computable；`previous_refund_rate` 取紧邻的前一个等长区间同口径值，不足以计算时为 None。
- 工具 `query_refund_rate(product_id, date_from, date_to)`：Guard 脱敏后模型只看到 `status/refund_tier/trend_tier/base_refund_tier/coverage_days/definition`，不出现金额和精确退款率；`reveals` 记录真实 `refund_rate`。
- 证据 `refund_rate`：`id=f"refund.{product_id}.{date_from}.{date_to}"`、`metric="refund_rate"`、`unit="ratio"`、`value=refund_rate`、`definition=...`、`period=业务日半开`、`source=SalesEvidenceSource`、`status` 按 coverage（覆盖<全部天数 → partial + limitation）。
- `query_service.margin_cushion(session, context, *, product_id) -> QueryValue`：source `"pricing.margin_cushion"`；data：`product_id, currency, list_price, unit_cost, total_fees, cushion_rate, status, limitations`。`as_of=datetime.now(UTC)`；`get_effective_cost` 无成本/无标价/固定费用币种不一致 → `not_computable`、`cushion_rate=None`；公式 `(list_price - unit_cost - total_fees) / list_price`（费用复用 `pricing_service._compute_total_fees` 或公开等价函数；如需把 `_compute_total_fees` 改为公开名称 `compute_total_fees`，保留旧名别名）。
- 工具 `query_margin_cushion(product_id)`：Guard 脱敏后模型只看到 `status/margin_tier/limitations`；`reveals` 记录真实 `cushion_rate`。
- 证据 `margin_cushion`：`id=f"margin.{product_id}"`、`metric="margin_cushion"`、`unit="ratio"`、`value=cushion_rate`；在 `evidence_schemas.py` 新增 `PricingEvidenceSource(kind="pricing_cost")` 并加入 `EvidenceSource` 判别联合（`report_evidence._items_for` 增加对应分支与校验分支；`evidence_schemas` 校验对手写/无值证据仍按现有 `check_metric` 适用）。
- `ANALYSIS_TOOL_NAMES` 追加 `"query_refund_rate"`、`"query_margin_cushion"`；更新 `test_agent_tools.py` 工具数 9→11、`test_analysis_agent_service.py` 14→16。

- [ ] **Step 1: 写失败测试**：退款率正常计算与缺数据 unknown；负退款调整原值计入；毛利有成本/无成本/无标价/费用币种不一致；工具输出不含金额；证据真实值。
- [ ] **Step 2: 运行确认失败**
- [ ] **Step 3: 实现**
- [ ] **Step 4: 运行 `uv run pytest tests/ecommerce/test_refund_margin_tools.py -q`**

---

### Task 9: 历史回看、非流式与流式 token 水合

**Files:**
- Modify: `backend/app/domains/analysis/analysis_agent_service.py`
- Modify: `backend/app/api/routes/analysis_agent.py`
- Modify: `backend/app/domains/analysis/masking.py`
- Test: `backend/tests/ecommerce/test_analysis_hydration.py`

**Interfaces:**
- `masking.py` 新增 `class TokenAliasHydrator`：`__init__(alias_map: Mapping[str,str])`；`feed(text: str) -> str` 输出可立即发送的部分（替换完整别名；末尾可能是 `s_` + 十六进制前缀且长度 < 最大别名长度时暂留）；`flush() -> str`。
- `stream()`：使用当前 `guard.reveals` 构建 alias_map；token 经过 hydrator 后再 yield；结束时 `flush()` 的内容随下一个 token 或 `done` 前发出；`done.answer`、报告文本同步水合。
- 本轮结束前调用 `save_turn_reveal(session, owner_id, thread_id, turn_seq, raw_payloads, reveals)` 并提交；`turn_seq` = 该 thread 已有揭示行数 + 1。
- `ask()`：返回前同样水合 `answer` 与 `report`，并保存揭示行。
- `extract_analysis_messages(messages, *, reveals_rows=None)`：按 human 消息序号轮次读取揭示行（传入 `load_turn_reveals` 结果），`finalize_report` 时传入该轮 `raw_payloads` 与 alias_map，正文与报告一起水合；`read_analysis_conversation_messages` 用 `AsyncSession` 查询 `AnalysisTurnReveal` 并按 thread_id + owner_id 过滤。

- [ ] **Step 1: 写失败测试**：hydrator 分片跨别名输出无半截、不丢字；`stream()` 的 token 事件里出现真实 SKU 且无 `s_xxxx`；历史恢复返回真实 SKU 与真实指标。
- [ ] **Step 2: 运行确认失败**
- [ ] **Step 3: 实现**
- [ ] **Step 4: 运行测试**

---

### Task 10: 工具参数中的 SKU 别名解析与 SSE 入参水合

**Files:**
- Modify: `backend/app/domains/analysis/agent_tools.py`
- Modify: `backend/app/domains/analysis/plan_schemas.py`（规划参数校验/说明）
- Test: `backend/tests/ecommerce/test_masking_alias_args.py`

**Interfaces:**
- `query_products(sku=...)`：若 `sku` 匹配 `SKU_ALIAS_PATTERN`，先 `masking.resolve_alias(sku)`；解析不到则返回 `invalid_argument`（提示使用 query_products 或 product_id）。
- 规划阶段、`product_lookup` 的提示词补充说明：SKU 参数可传别名或真实 SKU。
- `tool_start` 事件若携带参数（当前不携带则跳过）与 `guard.records[].arguments`：输出给 SSE/前端前把别名参数替换为真实 SKU（`record.arguments` 本身保留模型传入的别名，避免改动可观测语义之外的地方；若前端展示则用水合副本）。

- [ ] **Step 1: 写失败测试**：先查商品得到别名，再用别名调用 `query_products(sku=alias)` 返回同一商品；伪造别名返回 `invalid_argument`。
- [ ] **Step 2: 运行确认失败**
- [ ] **Step 3: 实现**
- [ ] **Step 4: 运行 `uv run pytest tests/ecommerce/test_masking_alias_args.py -q`**

---

### Task 11: 回归与全量验证

**Files:**
- Modify: 受影响的测试文件（按实际失败项改断言，不删除用例）

- [ ] **Step 1: 跑相关测试集合**  
Run: `uv run pytest tests/ecommerce/test_masking_policy.py tests/ecommerce/test_masking_crypto.py tests/ecommerce/test_masking_service.py tests/ecommerce/test_computation_tools_masking.py tests/ecommerce/test_report_pipeline.py tests/ecommerce/test_report_evidence.py tests/ecommerce/test_agent_tools.py tests/ecommerce/test_analysis_agent_service.py tests/ecommerce/test_refund_margin_tools.py tests/ecommerce/test_analysis_hydration.py tests/ecommerce/test_masking_alias_args.py tests/ecommerce/test_plan_mode.py tests/ecommerce/test_query_service.py tests/ecommerce/test_demo_dataset.py -q`
- [ ] **Step 2: 跑全量 `uv run pytest tests/ecommerce/ -q`，记录真实结果；失败按实际修复，不删除测试**
- [ ] **Step 3: 检查静态只读测试与迁移往返**
- [ ] **Step 4: 更新 `plan/handoffs/` 或在完成后汇报改动文件、测试结果、限制**
