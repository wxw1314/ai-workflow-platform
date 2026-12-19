# 项目地图

> 由 EC-004-A 于 2026-12-02 基于当前仓库核验。路径均为仓库相对路径。
> 标记约定：**事实** = 已在当前代码/数据库中验证；**待确认** = 需要 EC-004-B 决策。

## 项目与运行入口

- 仓库根目录：仓库根
- 后端入口：`backend/app/main.py`（`app.main:app`，见 `backend/pyproject.toml` 的 `[tool.fastapi] entrypoint`）
- 后端路由聚合：`backend/app/api/main.py` → `api_router`，统一挂载到 `settings.API_V1_STR`（默认 `/api/v1`）
- 前端入口：`frontend/src/main.tsx` + `frontend/src/routes/`（TanStack Router 文件式路由）
- 前端 API 客户端：`frontend/src/client/`（`@hey-api/openapi-ts` 从 `frontend/openapi.json` 生成，不得手工编辑）
- 本地启动（`backend/README.md`，**事实**）：
  1. 仓库根 `docker compose up -d db mailpit`
  2. `backend/` 下 `uv sync`
  3. `uv run bash scripts/prestart.sh`
  4. `uv run fastapi dev`
- 测试入口（**事实**）：`backend/scripts/test.sh` → `FASTAPI_ENV=development coverage run -m pytest tests/`；pytest 配置在 `backend/pyproject.toml`（无独立 pytest.ini）
- 前端测试：`frontend/` 下 `bunx playwright test`（`frontend/package.json`）

## 当前基础设施（逐项核验）

| 能力 | 当前实现 | 真实入口/配置位置 | 核验状态 | 核验日期 |
| --- | --- | --- | --- | --- |
| FastAPI | fastapi ≥0.141.1；lifespan 初始化 Langfuse/Checkpointer；请求日志中间件只记 path/status，不记请求体与头 | `backend/app/main.py`；`backend/pyproject.toml` | 事实 | 2026-12-02 |
| SQLModel / 数据库 | sqlmodel + psycopg3；同时存在同步 `engine` 与异步 `async_engine`/`async_session_maker`，注释写明“同步迁移期间暂时保留” | `backend/app/core/db.py` | 事实 | 2026-12-02 |
| 数据库连接可用性 | 只读连接成功；当前 public schema 共 24 张表 | 运行时核验 | 事实 | 2026-12-02 |
| Alembic 迁移 | 12 个版本文件，线性链；head = `e87e0cb945d5`（电商建表）；数据库 `alembic_version` 同为 `e87e0cb945d5` | `backend/app/alembic/versions/` | 事实 | 2026-12-02 |
| 电商数据表 | 13 张表全部存在：products、product_costs、orders、order_items、product_daily_metrics、inventory_snapshots、promotions、promotion_products、competitors、competitor_products、competitor_product_links、collection_runs、competitor_snapshots | `backend/app/models_ecommerce.py`；数据库 | 事实 | 2026-12-02 |
| LangChain / LangGraph | LangGraph `StateGraph(MessagesState)` + `ToolNode` + `tools_condition`；模型走 `init_chat_model`（OpenAI 兼容端点，配置来自 settings） | `backend/app/services/agent_service.py` | 事实 | 2026-12-02 |
| Agent Tools | **仅 1 个工具** `search_knowledge_base`，以闭包形式定义在 `AgentService._build_tools`，不是独立 Tool 模块；无电商领域工具 | `backend/app/services/agent_service.py:83-135` | 事实 | 2026-12-02 |
| RAG / Milvus | 三阶段检索：Embedding → Milvus 向量检索 → PostgreSQL 回查 chunk；Milvus collection `knowledge_chunks`，dim 1024，COSINE | `backend/app/services/retrieval_service.py`；`backend/app/services/vector_store_service.py`；`backend/app/services/embedding_service.py` | 事实 | 2026-12-02 |
| 文档入库 | 上传校验（扩展名白名单 .pdf/.txt/.docx、25MB 上限、魔数校验）→ 落盘 `backend/uploads/` → 解析切片 → 写 chunk 表 → 写 Milvus | `backend/app/services/document_service.py`；`backend/app/services/document_processing.py`；`backend/app/services/document_parser.py`；`backend/app/services/text_splitter.py` | 事实 | 2026-12-02 |
| SSE | `POST /knowledge-bases/{id}/agent/stream`，`StreamingResponse` + `text/event-stream`；事件类型 start/token/tool_start/tool_end/tool_retry/done/error；客户端断连时取消 producer 并 rollback | `backend/app/api/routes/knowledge_base_agent.py` | 事实 | 2026-12-02 |
| Checkpointer | LangGraph `AsyncPostgresSaver`，独立 psycopg 异步连接池，lifespan 初始化/关闭；thread_id = `user:{uid}:kb:{kbid}:session:{cid}` | `backend/app/core/checkpointer.py`；`backend/app/services/conversation_service.py` | 事实 | 2026-12-02 |
| Langfuse | 可选开关；lifespan 初始化客户端，Agent 运行配置注入 `CallbackHandler` 与 session/user/tags/元数据 | `backend/app/main.py:30-59`；`backend/app/services/agent_service.py:197-221`；`backend/app/core/config.py` | 事实 | 2026-12-02 |
| 前端路由与数据请求 | TanStack Router 文件路由 + TanStack Query；页面：login/signup/recover/reset、_layout 下 index、items、knowledge-bases(+详情+agent 对话)、workflows、admin、settings | `frontend/src/routes/`；`frontend/src/client/` | 事实 | 2026-12-02 |
| 工作流编辑器 | `workflows.tsx` 为纯前端 React Flow 画布（start/text/llm/condition/rag/tool/end 节点），**无后端 API、无持久化** | `frontend/src/routes/_layout/workflows.tsx`；`frontend/src/components/Workflow/` | 事实 | 2026-12-02 |
| 身份与权限 | JWT HS256 + `token_version`（改密/重置后旧 token 失效）；`Authorization: Bearer` 优先，回退 httpOnly Cookie；`CurrentUser`/`CurrentUserAsync` 两个依赖；superuser 另有依赖 | `backend/app/api/deps.py`；`backend/app/core/security.py`；`backend/app/models.py` | 事实 | 2026-12-02 |
| 租户模型 | 只有 `owner_id`（FK → `user.id`，CASCADE），**无独立 tenant 实体**；配置中无 tenant 字段 | `backend/app/models_ecommerce.py` 的 `EcommerceBase`；`backend/app/models.py` | 事实 | 2026-12-02 |
| 限流 | 进程内滑动窗口，按客户端 IP；限流项：登录/注册/找回密码/Agent；多实例部署不共享计数 | `backend/app/core/rate_limit.py`；`backend/app/core/config.py` | 事实 | 2026-12-02 |
| 可观测 | 请求 ID 透传（`x-request-id`）、结构化日志、Sentry（非 development） | `backend/app/main.py:26,78-110` | 事实 | 2026-12-02 |

## 电商业务能力现状

**事实：** 六个领域中，目前只有**数据模型与数据库约束**落地，**没有任何 Router、Schema、Service、Repository、Tool 或前端页面**。

- 证据：`grep -rn "models_ecommerce\|ProductDailyMetric\|CompetitorSnapshot" backend/app --include='*.py'` 仅命中 `backend/app/models.py`（注册 import）与 `backend/app/models_ecommerce.py` 自身。
- 六领域模型覆盖：products（products、product_costs）、sales（orders、order_items、product_daily_metrics、inventory_snapshots、promotions、promotion_products）、competitors（competitors、competitor_products、competitor_product_links、competitor_snapshots、collection_runs）。
- pricing：仅 `product_costs`（成本版本表）；无定价计算、毛利、情景模型。
- monitoring：无监控任务/告警规则表；`collection_runs` 归 competitors 采集。
- approvals：**完全无实现**（无表、无模型、无服务）。

## 现有模板遗留物（非电商领域，勿误认）

- `Item` 模型与 `/items` 路由、`frontend/src/routes/_layout/items.tsx`、`tests/api/routes/test_items.py`、`tests/crud/test_user.py` 均为 FastAPI 全栈模板示例，不属于六个电商领域。
- `frontend/src/routes/_layout/workflows.tsx` 是模板阶段的前端画布演示，后端无对应能力。

## 已知限制与注意事项

1. **同步/异步双会话并存**：`deps.py` 同时提供 `SessionDep`（同步）与 `AsyncSessionDep`（异步）。知识点/文档/会话主要用同步，Agent 与 RAG 检索用异步。**已由 ADR-004 明确**：电商新代码用同步 Session，异步边界用短生命周期同步 Session + `asyncio.to_thread`（机制已由 `test_session_boundary.py` 验证）。
2. **无 tenant 实体**：计划文档反复提到 tenant，但实现只有 `owner_id`。跨租户共享（如团队账号）目前无法表达。
3. **`app/crud.py` 单模块承载全部 CRUD**（user/item/kb/document/chunk/conversation，共约 26 个函数），没有按领域拆分；电商模型没有任何 CRUD。
4. **Tool 不是独立层**：唯一工具是 AgentService 内的闭包，捕获 `session`/`knowledge_base_id`。没有统一的 Tool 注册、参数校验或权限校验约定。
5. **Router 内存在直接查询**：`conversations.py` 的 `create_conversation` 在 Router 内直接 `session.exec(select(KnowledgeBase)...)` 做归属校验。这是既有耦合点，EC-004 不要求改造，但新领域不应复制。
6. **检索层的权限依赖调用方**：`retrieval_service.retrieve_chunks` 与 Milvus `search` 只按 `knowledge_base_id` 过滤，不校验 owner。安全性完全依赖 Router 先做的 KB 归属校验。新增调用方必须自行校验。
7. **路由前缀风格不统一**：`knowledge-bases`/`conversations` 用 router `prefix`；`documents`/`knowledge_base_agent` 无 prefix 并在路径中写全。新领域路由需统一。
8. **`frontend/src/client/` 为生成物**，后端接口变更后需 `bun run generate-client` 重新生成，不得手改。
9. **EC-002/EC-003 完成总结称电商文件“untracked”已过期**：`git ls-files` 确认 `models_ecommerce.py`、`e87e0cb945d5_add_ecommerce_tables.py`、`tests/ecommerce/` 均已被 Git 跟踪。以当前 Git 为准。
10. **本地无 Docker 守护进程**：`docker ps` 不可用，但数据库端口可直连（只读核验成功）；测试套件 `pytest tests/ecommerce/` 直连本地 DB 运行正常（2026-12-02，22 项通过）。
