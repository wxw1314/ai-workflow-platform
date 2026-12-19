# 经营分析会话对象绑定与 SystemMessage 优化 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 经营分析会话可绑定一个自有商品或竞品商品（也可不绑定），服务端校验并在 SystemMessage 与工具层约束查询对象；会话标题可创建时指定/重命名；压缩计划模式 SystemMessage。

**Architecture:** 在 `analysis_conversation` 表新增 `target_kind`/`target_id`/`target_name`；创建会话时服务端校验对象归属并快照名称；每次分析把会话绑定经 `analysis_agent_service.stream/ask` → `build_graph` 传入，共享 builder 生成对象片段注入 ReAct 与 plan 两种模式的 SystemMessage；`agent_tools.py` 的 `ToolCallGuard` 增加绑定校验，拦截跨对象和全局查询；`plan_schemas.py` 压缩 `_PLAN_SYSTEM_PROMPT` 与工具目录。

**Tech Stack:** FastAPI, SQLModel, Alembic, LangGraph/LangChain, pytest; React + TanStack Router + shadcn/ui, @hey-api/openapi-ts generated client.

**Spec:** `docs/superpowers/specs/2026-12-18-analysis-session-target-design.md`

## Global Constraints

- 不得手工编辑 `frontend/src/client/` 下自动生成的 OpenAPI SDK；接口变更后运行 `scripts/generate-client.sh`。
- 不得删除已有测试；不得 git commit/push/创建 PR（除非用户明确要求）。
- 归属身份只来自认证上下文（`current_user`/`QueryContext`），不信任前端传入的 user_id/tenant_id/owner_id。
- 会话归属校验规则与删除一致：不存在或非本人返回 404。
- 标题约束 1–255 字符（沿用 `AnalysisConversationBase`）。
- 不在仓库外创建计划文件；不改 `.env`。
- 旧会话 `target_kind`/`target_id` 为 NULL 时行为与现在完全一致。

## Review Focus

- 绑定会话中模型用 `query_products` 按 title/sku 模糊查到多个商品（含目标对象）：应放行仅返回目标对象，还是拦截？期望：能确定目标对象则只返回目标对象；无法确定返回 `session_target_mismatch`。
- 绑定会话中 `query_promotions`（product_id 可选）：期望只允许传目标 product_id；不传视作全局，返回 `session_target_mismatch`。
- 绑定会话中 `compare_competitor_prices` 可传 `product_id` 或 `competitor_product_id`：绑定 product 时只允许 product_id 等于目标；绑定 competitor_product 时只允许 competitor_product_id 等于目标。
- 会话绑定的对象被删除后继续发问：期望 SystemMessage 明确告知对象已不可用并建议新建会话，工具层按不存在的 ID 正常返回 not_found，不泄露也不崩溃。
- 已手动命名/修改过的标题：首条消息发送时不得被 `query.slice(0, 40)` 自动标题覆盖。

---

### Task 1: 模型字段、请求 schema 与 Alembic 迁移

**Files:**
- Modify: `backend/app/models.py:428-497`
- Create: `backend/app/alembic/versions/<rev>_analysis_conversation_target.py`
- Test: `backend/tests/ecommerce/test_analysis_conversations_api.py`

**Interfaces:**
- Produces: `AnalysisConversationBase` 增加 `target_kind: Literal["product","competitor_product"] | None = None`, `target_id: uuid.UUID | None = None`, `target_name: str | None = Field(default=None, max_length=255)`；新增 `AnalysisConversationUpdateRequest(SQLModel): title: str = Field(min_length=1, max_length=255)`；`AnalysisConversationPublic` 继承 base，自动包含上述 target 字段。
- Produces: `AnalysisConversation` ORM 表列 `target_kind: str | None`、`target_id: uuid.UUID | None`、`target_name: str | None`。

- [ ] **Step 1: 写失败测试** — 在 `test_analysis_conversations_api.py` 新增：

```python
class TestCreateAnalysisConversationTarget:
    def test_create_without_target(self, client, normal_user_token_headers):
        r = client.post(CONV_API, json={"title": "全局分析"}, headers=normal_user_token_headers)
        assert r.status_code == 200
        body = r.json()
        assert body["title"] == "全局分析"
        assert body["target_kind"] is None and body["target_id"] is None
```

- [ ] **Step 2: 运行确认失败** — `cd backend && uv run pytest tests/ecommerce/test_analysis_conversations_api.py::TestCreateAnalysisConversationTarget -v`；失败原因应为响应缺 `target_kind` 字段。

- [ ] **Step 3: 修改模型** — `AnalysisConversationBase` 增加：

```python
target_kind: Literal["product", "competitor_product"] | None = None
target_id: uuid.UUID | None = None
target_name: str | None = Field(default=None, max_length=255)
```

`AnalysisConversation` 表列同名（`target_kind: str | None = Field(default=None, max_length=32)`）。新增 `AnalysisConversationUpdateRequest`。

- [ ] **Step 4: 新增迁移** — 以当前 head `a9c1d2e3f4b5` 为 `down_revision`，`upgrade()` 对 `analysis_conversation` `add_column` 三列（`sa.String(length=32)`、`sa.Uuid()`、`sa.String(length=255)`，均可空），`downgrade()` `drop_column` 三列。

- [ ] **Step 5: 运行测试通过** — 同上命令 PASS；再跑 `uv run alembic upgrade head` 验证迁移可应用。

### Task 2: 创建会话服务端对象校验 + PATCH 重命名接口

**Files:**
- Modify: `backend/app/api/routes/analysis_agent.py:353-392`
- Test: `backend/tests/ecommerce/test_analysis_conversations_api.py`

**Interfaces:**
- Consumes: Task 1 的 `AnalysisConversationBase` target 字段、`AnalysisConversationUpdateRequest`。
- Produces: `POST /agent/analysis/conversations` 校验规则（见 Step 3）；`PATCH /agent/analysis/conversations/{conversation_id}` 请求体 `AnalysisConversationUpdateRequest`，返回 `AnalysisConversationPublic`，非本人/不存在 404。
- Produces: 校验函数 `_resolve_conversation_target(session, body, current_user) -> tuple[str | None, UUID | None, str | None]`（名字：`_validate_and_snapshot_target`）。

- [ ] **Step 1: 写失败测试** — 在 `test_analysis_conversations_api.py`：

```python
def _make_product(db, owner_id, sku="SKU-T1", title="商品A"):
    product = Product(owner_id=owner_id, sku=sku, title=title, platform=Platform.taobao, status=ProductStatus.active, list_price=10)
    db.add(product); db.commit(); db.refresh(product); return product
```

用例：
1. 同一用户创建带 `target_kind="product", target_id=<own product id>`：200，返回 `target_kind`/`target_id`/`target_name=="商品A"`（即使请求传了伪造 `target_name` 也被忽略，以库中对象为准）。
2. `target_kind` 传了但 `target_id` 为空（或反之）：422。
3. `target_id` 属于其他用户：422（或 404，**实现选 422**，detail 不含其他对象信息）。
4. 不存在 `target_id`：422。
5. `target_kind="competitor_product"` 用 `CompetitorProduct` 同理。
6. `TestRenameAnalysisConversation`：本人 PATCH 标题成功并反映在 GET 列表；他人会话 404；不存在 404；空标题 422。

- [ ] **Step 2: 运行确认失败** — 新建用例全部失败（PATCH 404/422 未实现；target 校验未实现）。

- [ ] **Step 3: 实现** — 在 `analysis_agent.py` 中：

```python
async def _resolve_conversation_target(*, session, body, current_user):
    has_kind = body.target_kind is not None
    has_id = body.target_id is not None
    if has_kind != has_id:
        raise HTTPException(status_code=422, detail="target_kind and target_id must be provided together")
    if not has_kind:
        return None, None, None
    if body.target_kind == "product":
        obj = await session.get(Product, body.target_id)
        owner_matches = obj is not None and obj.owner_id == current_user.id
        name = obj.title if obj else None
    else:
        obj = await session.get(CompetitorProduct, body.target_id)
        owner_matches = obj is not None and obj.owner_id == current_user.id
        name = obj.display_name if obj else None
    if not owner_matches:
        raise HTTPException(status_code=422, detail="target not found")
    return body.target_kind, body.target_id, name
```

创建路由调用它并写入列。新增路由：

```python
@router.patch("/agent/analysis/conversations/{conversation_id}", response_model=AnalysisConversationPublic)
async def update_analysis_conversation(*, session: AsyncSessionDep, current_user: CurrentUserAsync, conversation_id: UUID, body: AnalysisConversationUpdateRequest):
    conversation = await _get_analysis_conversation(session=session, conversation_id=conversation_id, current_user=current_user)
    conversation.title = body.title
    conversation.updated_at = models.get_datetime_utc()
    session.add(conversation); await session.commit(); await session.refresh(conversation)
    return AnalysisConversationPublic.model_validate(conversation, from_attributes=True)
```

- [ ] **Step 4: 测试通过** — `uv run pytest tests/ecommerce/test_analysis_conversations_api.py -v` PASS。

### Task 3: 计划模式 SystemMessage 压缩与工具目录精简

**Files:**
- Modify: `backend/app/domains/analysis/plan_schemas.py:265-339`
- Test: `backend/tests/analysis_planning/test_date_context.py`（或新建 `backend/tests/analysis_planning/test_plan_prompt.py`）

**Interfaces:**
- Produces: `build_tool_catalog(tools) -> str` 仅渲染 `- {tool.name}: {description 首行截断 120}`；`build_plan_system_prompt(catalog, *, date_context=None, target_block: str | None = None) -> str` 输出顺序：静态 `_PLAN_SYSTEM_PROMPT` 在前，随后可选 `target_block`，最后日期上下文 `context.prompt()` 与 `## 可用工具\n{catalog}`。动态部分（date/target）位于静态之后。
- Produces: `build_session_target_block(*, target_kind, target_id, target_name, available: bool) -> str` 放在 plan_schemas.py（供 Task 4/5 共用）。内容固定片段：

```
## 会话绑定对象
本会话固定分析单个对象：{名称}（类型：{product=自有商品 / competitor_product=竞品商品}，ID：{uuid}）。
只允许查询该对象的数据；用户要求分析其他商品/竞品或全店排名、列表类问题时，
停止并提示用户新建一个不绑定对象的会话。不要编造该对象以外的数据。
```
`available=False` 时追加：`该对象已被删除或不再可用；请提示用户新建会话重新选择对象，不要改用其他对象代替。`

- Produces: `_PLAN_SYSTEM_PROMPT` 压缩后仍保留这些语义规则（供测试断言关键词）：步骤数不超过 `{max_steps}`、禁止输出 `owner_id`/`user_id`/`tenant_id`、时间以日期上下文授权为准（不因空结果扩大范围）、算数用计算工具、空结果需如实说明。长度断言 `< 1000` 字符（当前约 1691）。

- [ ] **Step 1: 写失败测试** — 新建 `backend/tests/analysis_planning/test_plan_prompt.py`：

```python
class _T:
    def __init__(self, name):
        self.name = name
        self.description = "查询商品列表\n更多说明" 
        self.args_schema = type("A", (BaseModel,), {"__annotations__": {"sku": str}})

def test_catalog_is_name_and_one_line_purpose():
    text = build_tool_catalog([_T("query_products")])
    assert "query_products" in text and "查询商品列表" in text
    assert "参数：" not in text and "必填" not in text

def test_static_prompt_precedes_date_and_target():
    ctx = resolve_date_context("最近一周", now=NOW)
    text = build_plan_system_prompt("CATALOG", date_context=ctx, target_block="## 会话绑定对象\nX")
    assert text.index("## 可用工具") > text.index("## 会话绑定对象") > 0
    assert len(_PLAN_SYSTEM_PROMPT) < 1000
    for kw in ("{max_steps}", "tenant_id", "计算工具", "空结果"):
        assert kw in _PLAN_SYSTEM_PROMPT
    assert len(build_plan_system_prompt("C"*200, date_context=ctx)) < 2500
```

（测试中 `import` `_PLAN_SYSTEM_PROMPT`, `build_plan_system_prompt`, `build_tool_catalog`, `build_session_target_block`。）

- [ ] **Step 2: 运行确认失败**（缺 target_block 参数与 `build_session_target_block`）。

- [ ] **Step 3: 实现** — 改写 `_PLAN_SYSTEM_PROMPT` 去重合并；`build_tool_catalog` 去掉参数渲染；`build_plan_system_prompt` 加 `target_block` 参数并调整拼接顺序（静态 → target → 日期 → 工具目录）——注意日期属于动态，顺序改为 `prompt` → `target_block` → `date_context.prompt()` → `## 可用工具`。`build_replan_messages` 加 `target_block: str | None = None` 透传。

- [ ] **Step 4: 测试通过** — `uv run pytest tests/analysis_planning/test_plan_prompt.py tests/analysis_planning/test_date_context.py tests/ecommerce/test_plan_mode.py -v` PASS。

### Task 4: 工具层会话对象绑定校验

**Files:**
- Modify: `backend/app/domains/analysis/agent_tools.py`（`_ERROR_HINTS` line ~76、`ToolCallGuard`、`_invoke` ~line 297、`build_analysis_tools` line ~552、各工具 operation）
- Modify: `backend/app/domains/analysis/computation_tools.py`（`_guard_invoke` 处，全局计算工具在绑定会话放行与否：放行，因为输入依赖已查到的数据）
- Test: `backend/tests/ecommerce/test_agent_tools.py`

**Interfaces:**
- Produces: `SessionTarget = dataclass(frozen=True): kind: str; id: uuid.UUID; available: bool = True`（定义于 `agent_tools.py` 或 `query_schemas.py`，**放 `query_schemas.py`** 便于路由层 import）。
- Produces: `ToolCallGuard.__init__(..., target: SessionTarget | None = None)`；`_invoke` 在预算检查之后、缓存之前调用 `self._check_target(tool_name, arguments)`，不合法时用 `_reject(tool_name, arguments, "session_target_mismatch", message)` 返回结构化错误并记录。
- Produces: `_ERROR_HINTS["session_target_mismatch"] = "本会话已绑定固定分析对象，只能查询该对象；需要分析其他对象或全店数据时，请提示用户新建一个不绑定对象的分析会话。"`

校验规则（目标类型 `SessionTarget`，`target_id` 为 UUID 字符串）：
- `rank_products_by_sales`：绑定会话一律拒绝（全局排名）。
- `query_products`：绑定的是 product 时，若 `product_id` 给出且 ≠ 目标 → 拒绝；若 `product_id` 未给出但 `sku`/`title` 未给出 → 拒绝（全局列表）；若给了 sku/title 则放行，由 `query_products` 的 operation 在结果中只保留目标对象（必要时用目标 `product_id` 改查精确查询；若过滤后不含目标则返回空 + notes）。绑定的是 competitor_product 时 `query_products` 一律拒绝。
- `query_competitors`：绑定 competitor_product 时若 `competitor_id` 缺省（列表模式）→ guard 拒绝（全局列表）；给出 `competitor_id` 时放行到 operation，由 operation 把结果 items 过滤为仅 `id == target_id` 的竞品商品（guard 无法查库，过滤在 `build_analysis_tools` 的 operation 里按 target 做；若过滤后为空返回 `session_target_mismatch` 并在 notes/error 中提示）。绑定 product 时 `query_competitors` 放行？**拒绝** —— 绑定 product 的会话不涉及竞品列表查询，按全局查询拒绝。
- `query_competitor_snapshots`：绑定 competitor_product 时 `competitor_product_id` 必须等于目标；绑定 product 时拒绝。
- `compare_competitor_prices`：绑定 product 时 `product_id` 必须等于目标且 `competitor_product_id` 未给出；绑定 competitor_product 时 `competitor_product_id` 必须等于目标且 `product_id` 未给出。
- product 专属工具（`query_product_sales`、`compare_sales_periods`、`query_inventory`、`query_refund_rate`、`query_margin_cushion`）：绑定 product 时 `product_id` 必须等于目标；绑定 competitor_product 时拒绝（除非工具仅凭 competitor_product_id —— 这些工具只接受 product_id，所以拒绝）。
- `query_promotions`：绑定 product 时 `product_id` 必须等于目标（不传 → 拒绝）；绑定 competitor_product 时拒绝。
- 绑定会话中工具 `available=False`：仍执行上述校验；`query_*` 目标 ID 精确查询放行（会返回 not_found）。
- 未绑定（`target=None`）：全部放行，行为不变。

- [ ] **Step 1: 写失败测试** — 在 `test_agent_tools.py` 新增：

```python
@pytest.mark.parametrize("tool_name,args", [
    ("rank_products_by_sales", {"date_from": "2026-01-01", "date_to": "2026-01-31"}),
    ("query_products", {}),
    ("query_product_sales", {"product_id": OTHER_ID, "date_from": "2026-01-01", "date_to": "2026-01-31"}),
    ("query_promotions", {"product_id": OTHER_ID}),
])
def test_bound_product_session_rejects_global_and_other_target(...):
    ... guard = ToolCallGuard(target=SessionTarget(kind="product", id=PRODUCT_ID))
    payload = payload_of(tools[tool_name].invoke(args))
    assert payload["ok"] is False and payload["error"]["code"] == "session_target_mismatch"
```

另加：同一 target product 的 `query_product_sales` / `query_products(product_id=PRODUCT_ID)` 放行并 ok；绑定 competitor_product 时 `query_competitor_snapshots(competitor_product_id=target)` 放行、`query_product_sales` 拒绝；未绑定 guard 的 `query_products` 仍返回列表（回归）。

- [ ] **Step 2: 运行确认失败**。

- [ ] **Step 3: 实现** — 按上规则实现 `_check_target`、`SessionTarget`、`_ERROR_HINTS` 条目、`build_analysis_tools(..., target=None)` 与 `build_graph`/`_build_all_tools` 透传、`query_competitors` 过滤。

- [ ] **Step 4: 测试通过** — `uv run pytest tests/ecommerce/test_agent_tools.py -v` PASS 且既有测试不回归。

### Task 5: 分析服务注入绑定片段并贯通路由

**Files:**
- Modify: `backend/app/domains/analysis/analysis_agent_service.py`（`build_graph`, `_build_all_tools`, `_build_react_graph` ~line 560-640, `_build_plan_graph` plan_node ~line 700-800, `synthesize_node` ~line 855, `stream` ~line 1041, `ask` ~line 1334）
- Modify: `backend/app/api/routes/analysis_agent.py`（`_get_agent_context` 返回 conversation 已含 target 字段；`run_analysis_agent`/`stream_analysis_agent` 传入 target；`_get_agent_context` 用 `_resolve_target_available(session, conversation)` 判断对象是否仍存在）
- Test: `backend/tests/ecommerce/test_analysis_agent_service.py`（或 `backend/tests/analysis_planning/test_plan_prompt.py`）

**Interfaces:**
- Produces: `AnalysisAgentService.stream/ask(..., target: SessionTarget | None = None)`；`build_graph(..., target=None)`；`_build_all_tools(..., target=None)`。
- Produces: 在 `_build_react_graph.call_model` 构造 SystemMessage 为 `f"{_SYSTEM_PROMPT}\n{target_block}\n{dates.prompt()}"`（target_block 为空时省略）；plan 的 `plan_node` 传 `target_block` 给 `build_plan_system_prompt`，`_repair_plan` 传 `target_block` 给 `build_replan_messages`，`synthesize_node` 系统消息中同样加入 `target_block`。
- Produces: 路由层 `_session_target_from_conversation(sync_session, conversation, view_all)` → `SessionTarget | None`，查 `Product`/`CompetitorProduct` 是否存在（按 id；不存在则 `available=False`）。注意同步 Session 查询用 `sync_session.get(...)`。

- [ ] **Step 1: 写失败测试** — 测试用 mock 构造 `AnalysisAgentService.__new__` 或调用 `build_session_target_block` + 检查：向 `_build_react_graph` 的 model 捕获传入消息含 `会话绑定对象` 与 target ID；plan 模式捕获 `_plan_once` 传入的 SystemMessage 含 target ID 且含日期上下文；无 target 时不含。可直接测 `build_session_target_block` 与 `build_plan_system_prompt(target_block=...)` 单测 + 一个用 `run_case_deterministic` 风格 graph 测试（参照 `test_plan_mode.py` `test_plan_graph_locks_dates_through_empty_result_replan` 的构造方式）。

- [ ] **Step 2: 运行确认失败**。

- [ ] **Step 3: 实现** — 修改 service 与 routes 透传 target；`_get_agent_context` 中构造 `SessionTarget`（使用 async session 查询 `Product`/`CompetitorProduct` 的 `owner_id` 或仅存在性；superuser 可 view_all）。

- [ ] **Step 4: 测试通过** — `uv run pytest tests/ecommerce/test_analysis_agent_service.py tests/analysis_planning -v` PASS。

### Task 6: 重新生成前端客户端与实现弹框、重命名

**Files:**
- Regenerate: `frontend/src/client/`（运行 `scripts/generate-client.sh`）
- Modify: `frontend/src/routes/_layout/analysis.tsx`
- Test: `cd frontend && bun run build`（类型检查）与手动/浏览器验证（若可运行 dev server）

**Interfaces:**
- Consumes: 生成的 `AnalysisAgentService.agentUpdateAnalysisConversation`、`AnalysisConversationBase`/`AnalysisConversationPublic` 新 target 字段、`ProductsService.listProducts`、`CompetitorProductsService.productsListCompetitorProducts`、`CompetitorsService.listCompetitors`。
- Produces: `+` 按钮打开 `Dialog`：类型单选（`自由商品` / `竞品` / `不选`）；自由商品：搜索框（按 title 或 sku 调 `listProducts`，传 sku/title 参数，若生成类型无该参数则用 query 过滤/仅传 limit 100 的列表本地过滤）；竞品：选择竞品（`listCompetitors`）后列该竞品下 `listCompetitorProducts` 选择；标题输入框：选了对象自动填 `${name}的分析`，不选对象时为空且为空时确认按钮 disabled；确认后 `createConversation(title, target)`（扩展 `createConversation(title, signal, target?)` 发送 `body: { title, target_kind, target_id }`），并关闭对话框。
- Produces: 会话列表每行增加重命名按钮（`Pencil` 图标，`aria-label="重命名会话"`），点击弹小 Dialog 输入新标题（1–255，空时禁用确认），调用 PATCH 成功后更新 `conversations` 列表并关闭。
- Produces: 无活动会话时点击发送也先打开新建弹框（标题预填 `query.slice(0,40)` 可改），确认后创建会话再发送；已有活动会话直接发送，不再自动改标题（保留既有会话标题，包括自动生成的）。首次发送的自动建会话分支 `createConversation(query.slice(0,40))` 移除，由弹框创建代替。

- [ ] **Step 1: 运行 `scripts/generate-client.sh`** 生成客户端（检查 git diff 仅预期类型/服务变化）。
- [ ] **Step 2: 实现弹框与重命名**（组件内联在 `analysis.tsx`，使用现有 `Dialog`/`Select`）。
- [ ] **Step 3: 类型检查** — `cd frontend && bun run build` 或 `bunx tsc --noEmit` 通过。
- [ ] **Step 4: 验证** — 启动 dev server（若环境允许），验证：点 `+` 弹框、选商品标题预填、不选标题为空禁用确认、创建后侧边栏显示标题、重命名生效、绑定会话发送分析请求携带 session_id。若无法启动浏览器，明确说明未验证 UI。

### Task 7: 端到端后端回归

**Files:**
- Test: 运行现有测试集

- [ ] **Step 1:** `cd backend && uv run pytest tests/ecommerce tests/analysis_planning -q` 全部通过（如相关数据库不可用则记录失败原因并说明）。
- [ ] **Step 2:** 检查 `git diff --stat` 确认未触碰 `.env`、生成客户端仅由脚本产生。
