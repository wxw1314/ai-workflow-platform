# 系统架构

## 整体结构

```
┌──────────────────────────────────────────────────────────────────┐
│  前端（React 18 + TanStack Router + Tailwind + shadcn/ui）       │
│  11 个业务页面 | OpenAPI 生成客户端（frontend/src/client/）       │
└──────────────────────────┬───────────────────────────────────────┘
                           │  HTTP REST + Server-Sent Events (SSE)
┌──────────────────────────▼───────────────────────────────────────┐
│  FastAPI 路由层                                                   │
│  28 个路由模块  |  JWT + httpOnly Cookie 认证  |  owner_id 隔离  │
│  进程内滑动窗口限流（IP 维度）                                    │
└──────────────────────────┬───────────────────────────────────────┘
                           │
       ┌───────────────────┼──────────────────────────────────┐
       ▼                   ▼                                  ▼
┌──────────────┐  ┌────────────────────────┐       ┌──────────────────┐
│  领域层      │  │  Agent 层              │       │  RAG / 知识库层  │
│ app/domains/ │  │ agent_service.py       │       │ retrieval_service│
│              │  │ analysis_agent_service │       │ vector_store_svc │
│ - products   │  │                        │       │ embedding_service│
│ - sales      │  │ LangGraph StateGraph   │       │ document_service │
│ - competitors│  │ 7 个经营分析工具       │       │                  │
│ - pricing    │  │ SSE 事件流             │       │ 文档上传 → 切片  │
│ - approvals  │  │ AsyncPostgresSaver     │       │ → Embedding      │
│ - monitoring │  │ Langfuse 追踪（可选）  │       │ → Milvus 写入    │
│ - analysis   │  └────────────┬───────────┘       │                  │
└──────┬───────┘               │                   └──────────┬───────┘
       │                       │                              │
       └───────────────────────┼──────────────────────────────┘
                               │
              ┌────────────────┼────────────────┐
              ▼                ▼                ▼
       ┌─────────────┐  ┌────────────┐  ┌────────────────┐
       │ PostgreSQL  │  │  Milvus    │  │  百佑 LLM API  │
       │  (主库)     │  │ (向量检索) │  │ (OpenAI 兼容)  │
       │             │  │ 1024 维    │  │ Claude Sonnet  │
       │ LangGraph   │  │ COSINE     │  │                │
       │ Checkpoint  │  │            │  │                │
       └─────────────┘  └────────────┘  └────────────────┘
```

## 目录结构

```
.
├── backend/
│   ├── app/
│   │   ├── main.py                    # FastAPI lifespan、CORS、中间件
│   │   ├── api/
│   │   │   ├── main.py                # api_router：聚合所有路由
│   │   │   ├── deps.py                # 认证依赖：CurrentUser / SessionDep
│   │   │   └── routes/                # 28 个路由模块
│   │   ├── domains/                   # 电商领域（6+1）
│   │   │   ├── products/              # 商品与成本版本
│   │   │   ├── sales/                 # 订单、指标、库存、促销
│   │   │   ├── competitors/           # 竞品、快照、CSV 导入、Provider
│   │   │   ├── pricing/               # 定价试算
│   │   │   ├── approvals/             # 审批状态机与执行
│   │   │   ├── monitoring/            # 采集任务与告警
│   │   │   └── analysis/             # 经营分析 Agent 工具与证据结构
│   │   ├── services/                  # 模板遗留层（不迁移）
│   │   │   ├── agent_service.py       # LangGraph 通用 Agent
│   │   │   ├── analysis_agent_service.py  # 经营分析专用 Agent
│   │   │   ├── retrieval_service.py   # RAG 三阶段检索
│   │   │   ├── vector_store_service.py
│   │   │   └── embedding_service.py
│   │   ├── core/
│   │   │   ├── config.py              # Pydantic Settings
│   │   │   ├── db.py                  # 同步 + 异步 SQLModel 引擎
│   │   │   ├── security.py            # JWT + Cookie
│   │   │   ├── checkpointer.py        # LangGraph AsyncPostgresSaver
│   │   │   └── rate_limit.py          # 进程内限流
│   │   ├── models.py                  # 用户/知识库模型 + 电商模型注册
│   │   ├── models_ecommerce.py        # 14 张电商表
│   │   ├── models_approval.py         # 审批相关表
│   │   └── models_audit.py            # 操作审计日志
│   ├── evals/                         # Agent 评测集（EC-056）
│   │   ├── cases.py                   # 50 条版本化 EvalCase
│   │   ├── assertions.py              # 7 个确定性断言
│   │   ├── runner.py                  # mock + 真实 LLM 执行器
│   │   └── report.py                  # 回归报告与门槛检查
│   ├── scripts/
│   │   ├── seed_demo_dataset.py       # 演示商品/订单/指标/库存/促销
│   │   ├── seed_demo_competitors.py   # 演示竞品与价格快照
│   │   └── prestart.sh                # 迁移 + 创建超级用户
│   └── tests/
│       └── ecommerce/                 # 1100+ 条后端测试
├── frontend/
│   └── src/
│       ├── routes/_layout/            # 11 个业务页面
│       └── client/                    # OpenAPI 生成客户端（禁止手改）
└── docs/                              # 本目录：项目文档
```

## 路由清单

| 路由模块 | 路径前缀 | 说明 |
|---|---|---|
| `products.py` | `/api/v1/products` | 商品 CRUD（软删） |
| `orders.py` | `/api/v1/orders` | 订单只读 |
| `product_metrics.py` | `/api/v1/product-metrics` | 日指标 |
| `inventory.py` | `/api/v1/inventory` | 库存快照 |
| `promotions.py` | `/api/v1/promotions` | 促销只读 |
| `sales_stats.py` | `/api/v1/sales` | 销售统计 |
| `sales_performance.py` | `/api/v1/performance` | 商品表现 |
| `competitors.py` | `/api/v1/competitors` | 竞品 CRUD |
| `competitor_products.py` | `/api/v1/competitor-products` | 竞品商品与关联 |
| `competitor_snapshots.py` | `/api/v1/competitor-products/{id}/snapshots` | 价格历史 |
| `competitor_imports.py` | `/api/v1/competitor-imports` | CSV 导入 |
| `competitor_analysis.py` | `/api/v1/competitor-products/{id}/price-change` | 价格分析 |
| `pricing.py` | `/api/v1/pricing` | 定价试算 |
| `approvals.py` | `/api/v1/approvals` | 审批状态机 |
| `audit.py` | `/api/v1/audit` | 操作审计日志 |
| `analysis_agent.py` | `/api/v1/agent/analysis` | 经营分析 Agent（SSE） |
| `monitoring_tasks.py` | `/api/v1/monitoring` | 监控任务 |
| `alerts.py` | `/api/v1/alerts` | 告警 |
| `knowledge_bases.py` | `/api/v1/knowledge-bases` | 知识库 CRUD |
| `knowledge_base_agent.py` | `/api/v1/knowledge-bases/{id}/agent` | 知识库 Agent（SSE） |

## Agent 架构

经营分析 Agent 基于 LangGraph `StateGraph(MessagesState)`：

```
用户消息
    │
    ▼
ReAct 节点（LLM bind_tools）
    │  当 LLM 选择工具
    ▼
ToolNode（7 个经营分析工具）
    ├── get_sales_trends        # 销售趋势
    ├── get_product_performance # 商品表现排名
    ├── get_inventory_status    # 库存状态
    ├── get_competitor_prices   # 竞品价格
    ├── get_pricing_suggestion  # 定价建议
    ├── get_promotion_context   # 促销背景
    └── search_knowledge_base   # RAG 知识库检索
    │
    ▼  工具结果返回 LLM
ReAct 节点（继续推理）
    │
    ▼
生成分析报告（AnalysisReport）
    └── 通过 SSE 事件流推送前端
```

**SSE 事件类型**：`start` / `token` / `tool_start` / `tool_end` / `tool_retry` / `report` / `done` / `error`

**安全控制**：
- `owner_id` 由服务端认证上下文注入，不经过 LLM。
- 工具参数通过 Pydantic Schema 校验，LLM 无法注入 `user_id` / `tenant_id`。
- 工具结果中的敏感数值（价格→价格指数，数量/营收→区间）在返回前脱敏。
- RAG 数据块与系统提示之间有边界标记中性化，防伪造注入。

## 数据安全与隔离

- **租户隔离**：所有业务表通过 `owner_id`（FK → `user.id`）隔离，Service 层强制过滤，无多租户实体。
- **审批→执行分离**：外部写操作（调价、促销发布）须经持久化审批；执行前重新校验审批状态、payload hash、幂等键。
- **只追加审计**：`ApprovalAction` 和 `AuditLog` 只追加，不物理删除。
- **CSRF 防护**：Cookie 会话写操作校验 `Origin`。

## 迁移链

24 个 Alembic 版本，线性顺序：

```
e2412789c190 → initialize_models
...（模板基础表）
e87e0cb945d5 → add_ecommerce_tables
c5d8e2f1a9b3 → competitor_status
d9a4b7c3e1f6 → competitor_snapshots_source
f3b8c1d5a7e2 → competitor_import_batches
a7c3d9e1f2b4 → promotion_products_owner
c8e5f2a9b4d1 → pricing_fee_configs
d1f4c7a9e2b6 → approval_tables
e2a5d8b1c3f7 → action_executions
43e0b5eb193b → audit_logs
5e6f14bdc05d → monitoring_tasks_and_runs
655acfd1f343 → alerts_and_notifications
a1c7e3f9d5b2 → analysis_conversation
```

在 `backend/` 目录运行迁移：

```bash
uv run alembic upgrade head
```
