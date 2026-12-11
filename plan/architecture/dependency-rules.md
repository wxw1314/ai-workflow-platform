# 分层职责与依赖规则

> 状态：**EC-004-B 设计（2026-12-02）**，基于 EC-004-A 当前仓库核验 + 用户已确认的 5 条架构决策。
> “已实现”= 当前代码存在；“目标约定”= 新代码必须遵守，现有模板代码渐进适配，不一次性迁移。

## 1. 分层职责

| 层 | 职责 | 不应承担 | 现状 |
| --- | --- | --- | --- |
| Router | HTTP 边界、依赖注入、请求解析、响应映射、限流与认证依赖 | 复杂业务规则、直接编排多表事务、拼装领域内部查询 | 已实现（存在少量 Router 内直查，见 §6） |
| Schema | 请求/响应/跨层数据契约，字段校验与分页上限 | 数据库查询、业务流程、持久化 | 已实现（集中在 `models.py`，新领域按包分放） |
| Service | 业务规则、事务边界、领域协作、权限校验入口 | 依赖 FastAPI Router、直接依赖 LLM/Agent | 部分实现（仅知识库/文档/RAG），电商领域为零 |
| Repository / 数据访问 | 持久化模型与受控查询，统一封装过滤条件 | Agent 规划、HTTP 响应、跨领域业务规则 | 现状为 `crud.py` 函数式；新领域在包内自持 |
| Model | 表结构与约束 | 业务编排 | 已实现（`models_ecommerce.py`） |
| Tool | 暴露给 Agent 的工具契约、参数校验、身份与所有权校验，委托 Service | 自行拼 SQL、直接持有业务 session 做查询、绕过 Service | 仅 1 个闭包工具，非独立层 |
| Agent / Graph | 任务规划、工具选择、状态流转、结果综合 | 直接访问数据库、绕过业务权限 | 已实现（LangGraph ReAct） |

## 2. 依赖方向（目标约定）

```
Router ──► Service ──► Repository/Model
Tool   ──► Service ──► Repository/Model
Agent/Graph ──► Tool ──► Service
Service(领域A) ──► 领域B 的公开接口（public service / use case）
```

**允许**

- Router → 本领域 Service；Router → 认证依赖取可信身份。
- Tool → 本领域公开 Service。
- Service → 本领域 Repository/Model；Service → 其他领域的**公开接口**。
- Agent/Graph → Tool，或应用层用例（use case）。

**禁止**

- Service 依赖 Router 或任何 FastAPI 请求对象。
- Repository/Model 依赖 Service、Router、Agent。
- Tool 直接 `session.exec(...)` 访问表，或绕过 Service 写库。
- 跨领域直接 import 对方的内部 Repository / CRUD / 私有模型逻辑。
- Agent/LLM 直接访问数据库、生成或执行任意 SQL/Shell。
- 领域间形成循环依赖。
- 普通只读查询路径触发外部写操作。

**无环约束**

- 整体依赖必须构成有向无环图（DAG）：调用方向只能向下（Agent → Tool → Service → Repository/Model），不允许反向回调。
- 跨领域只经由公开接口，同一协作链路方向保持单一。
- 两个领域需要相互协作时，把编排上移到应用层 use case，而不是双方互相 import 内部实现。
- 共享值对象（ID、枚举、DTO）放在不依赖业务领域的公共位置，不反向依赖领域服务。

## 3. 跨领域协作约定

- 每个领域包通过 `__init__.py` 或 `public.py` 导出**公开接口**；包内其余模块视为私有。
- 跨领域只传标识（如 `product_id`、`owner_id`）与 DTO，不传对方的 ORM 对象去修改。
- 领域间共享数据库外键，但不共享写路径：例如 `order_items.product_id` 只引用 products，不修改商品。
- 应用层用例（跨多个领域的编排）放在明确的 use case / application service 中，不塞进任一领域内部。

## 4. 权限上下文流转

- 身份唯一来源：`app/api/deps.py` 的 `CurrentUser` / `CurrentUserAsync`（JWT + httpOnly Cookie，含 `token_version` 校验）。
- `owner_id` 一律由服务端认证上下文取值，**禁止**信任请求体/查询参数中的 `user_id` / `tenant_id`。
- 流转链路：`TokenDep`（JWT / httpOnly Cookie）→ `get_current_user(_async)` 校验并返回 `User` → Router 取得 `CurrentUser` → Router 把 `User`（或 `owner_id`）显式传给 Service → Repository 查询附加 `owner_id` 条件。
- 对象级权限校验位置：
  - 读取/列表：Repository 查询**必须**带 `owner_id` 过滤；缺失视为越权，不返回全表结果。
  - 修改/删除/外部写：Service 先按 `owner_id` 加载目标对象，未命中或归属不符直接拒绝；不得先改后查。
  - 任何情况下都不得只依赖前端或 Router 的参数校验。
- Tool 的 LLM 参数只描述业务意图；`owner_id` 由调用方从可信上下文注入，**不作为工具参数暴露给模型**。
- 现状缺口：`retrieval_service` / Milvus `search` 只按 `knowledge_base_id` 过滤、不校验 owner，安全性依赖 Router 先做 KB 归属校验。新领域 Tool/Service 必须自行补齐 owner 校验，不得沿用该假设。

## 5. 同步/异步会话边界（决策 4）

**约定：** 电商新代码统一使用**同步 SQLModel `Session`**，不随意混用。

- Router 使用 `SessionDep`；领域 Service 接收 `Session`。
- Agent/SSE 运行在异步上下文，当前使用 `AsyncSession`（既有知识库/RAG 实现）。
- **跨边界规则**：异步 Agent 调用同步领域 Service 时，必须：
  1. 在该工具/用例内部创建**短生命周期同步 Session**（`with Session(engine)`），不复用请求级 `AsyncSession`；
  2. 通过 `asyncio.to_thread` 执行阻塞 DB 访问，避免阻塞事件循环；
  3. 事务在同步 Session 内自行 commit/rollback，不让异步请求会话承担电商写事务。
- 全面迁移到异步 DB 访问属于独立技术评估，**不在 EC-004 范围**。
- 现状事实：`agent_service.py` / `retrieval_service.py` 直接用 `AsyncSession`；知识库主体路由用同步 `SessionDep`。两者并存是既有状态，新领域不得扩大混用面。

## 6. 权限与耦合现状（A 阶段证据）

| 位置 | 问题 | 处理 |
| --- | --- | --- |
| `app/api/routes/conversations.py` | Router 内直接 `select(KnowledgeBase)` 做归属校验 | 既有耦合，不要求 B 改造；新领域不复制 |
| `app/services/retrieval_service.py` | 仅按 KB 过滤，不校验 owner | 新调用方自行校验 |
| `app/services/vector_store_service.py` | Milvus `search` 仅按 KB 过滤 | 同上 |
| `app/services/agent_service.py` | Tool 为闭包，捕获 session；无参数/权限校验层 | 新 Tool 改为独立契约 + Service 委托 |
| 全仓库 | 无 tenant 实体，仅 `owner_id` | 视为用户级隔离；多主体需单独立项 |

## 7. 审批与执行隔离（决策 5）

- 审批域独立于普通查询域；查询能力不得触发外部写。
- 审批通过 ≠ 执行完成：**审批记录**与**执行记录**分开持久化。
- 外部写（调价、促销发布等）执行前必须重新校验：审批状态、授权范围、数据有效性、幂等键。
- 执行服务只接受“已批准且未执行”的审批记录作为输入；普通 Service 不得直接调用外部写。
- 状态机与字段设计见 `module-boundaries.md` §approvals 与 ADR-005。

## 8. 验证方式

- 依赖方向：`backend/tests/ecommerce/test_dependency_direction.py` 静态检查（AST 解析 import）：
  - `services/` 不得 import `app.api.*`；
  - `crud.py` 不得出现电商模型（防止新电商逻辑回流）；
  - `app/domains/` 包存在且可导入。
- 权限上下文：`backend/tests/ecommerce/test_owner_isolation.py` 提供 owner 过滤的正/反面对照用例。
- 会话边界：`backend/tests/ecommerce/test_session_boundary.py` 验证短生命周期同步 `Session` + `asyncio.to_thread` 机制可用。
- 以上检查均已纳入 `pytest tests/ecommerce/`，随测试套件执行；后续业务 EC 新增依赖规则时同步扩展静态检查。
