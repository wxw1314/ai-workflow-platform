# 电商领域模块边界

> 状态：**EC-004-B 设计（2026-12-02）**。基于 EC-004-A 代码盘点 + 用户确认的 5 条架构决策。
> 标记：**已定** = 用户已决策；**目标** = 新代码约定但尚未实现；**待定** = 仍在后续业务 EC 定义。

## 1. 总体结构

电商新业务采用 `app/domains/<domain_name>/` 独立 package（决策 3）。现有模板代码（`app/api/routes/`、`app/crud.py`、`app/services/`）**不一次性迁移**，按实际需求渐进适配。

目标目录形态（示意，不在本阶段创建空目录）：

```
backend/app/domains/
  products/      models.py  schemas.py  service.py  repository.py  __init__.py(公开接口)
  sales/         ...
  competitors/   ...
  pricing/       ...
  monitoring/    ...
  approvals/     ...
```

- 每个领域自持 `models / schemas / service / repository`；`__init__.py` 或 `public.py` 只导出公开接口。
- 表仍注册进同一 Alembic Metadata：`app/models.py` 末尾统一 import 各领域 models（沿用 EC-003 现有做法）。
- 包内其余模块对跨领域视为私有，禁止 import 对方内部 repository/crud。

## 2. 六领域职责（决策后）

| 领域 | 负责业务概念 | 拥有的表 / 数据 | 对外能力（目标） | 禁止承担 | 状态 |
| --- | --- | --- | --- | --- | --- |
| **products** | 自有商品主数据、状态、SKU、**成本版本** | `products`、`product_costs` | 商品 CRUD、成本版本读写、按 owner 查询 | 不做毛利/定价计算；不承载订单分析 | 仅模型；归属已定 |
| **sales** | 订单、订单行、日指标、库存快照、促销配置 | `orders`、`order_items`、`product_daily_metrics`、`inventory_snapshots`、`promotions`、`promotion_products` | 订单导入/查询、指标聚合、库存与促销表现查询 | 不采集竞品；不编造缺失指标（NULL≠0）；促销**发布**须经 approvals | 仅模型 |
| **competitors** | 竞品主体、竞品商品、自有↔竞品映射、价格快照 | `competitors`、`competitor_products`、`competitor_product_links`、`competitor_snapshots` | 竞品与商品维护、快照幂等写入/查询、映射维护 | 不管理采集运行状态（归 monitoring）；不编造不可观测指标 | 仅模型 |
| **pricing** | 定价情景、情景明细、毛利与定价计算、建议价 | **新增** `pricing_scenarios`、`pricing_scenario_items`（含成本/价格快照）；只读消费 `product_costs` | 毛利计算、情景创建/模拟、建议价（只读或建议） | 不写 `product_costs`；不直接执行未审批的外部调价 | 待建（本阶段不建表） |
| **monitoring** | 采集任务定义、执行状态、运行记录、失败信息、告警规则 | **拥有** `collection_runs`；告警规则表待定 | 采集任务 CRUD、运行记录查询、失败汇总 | 不拥有竞品业务事实（只引用）；不直接写 competitor_snapshots（通过 competitors 领域接口） | `collection_runs` 归属已定 |
| **approvals** | 审批请求、状态机、执行授权记录、审计 | **新增**审批相关表（本阶段不建） | 提交审批、查询状态、校验授权、记录执行结果 | 不混入普通只读查询；不绕过审批执行外部写 | 无实现，B 只设计 |

## 3. 关键归属与协作接口

- **`product_costs` → products（已定）**：作为商品基础数据的历史记录。pricing **只读**消费，不写。成本版本仍由排他约束保证区间不重叠。
- **定价情景 → pricing（已定）**：`pricing_scenarios` / `pricing_scenario_items` 保存“计算时使用的成本、价格等快照”，保证历史结果可追溯、可复现。这是**快照式**记录，不复用 `product_costs` 现值。
  - 影响：情景一旦生成，即使商品成本后续变更，历史情景仍可复现（依赖快照字段）。
  - 待定：情景明细的度量维度（SKU/渠道/期间）、是否支持版本化重算。
- **`collection_runs` → monitoring（已定）**：monitoring 负责采集任务创建、执行状态、运行记录、失败信息。competitors 负责竞品实体、竞品商品、竞品价格。
  - 协作接口：采集完成后，monitoring 通过 **competitors 的公开写入接口** 把结果写入 `competitor_products` / `competitor_snapshots`；monitoring **不直接写**竞品业务表。
  - 现状事实：`competitor_snapshots.collection_run_id → collection_runs.id ON DELETE SET NULL` 已存在，是天然关联点，可保留。
- **促销发布 → approvals**：`promotions` 配置归 sales；发布为外部写，须经 approvals 持久化审批后由执行服务重新校验。
- **共享外键**：`order_items.product_id → products.id (RESTRICT)`、`competitor_product_links.product_id → products.id`，只做引用，不跨领域改数据。

## 4. Agent / RAG 集成点（目标）

- Tool 作为独立契约暴露给 Agent，参数只描述业务意图；`owner_id` 由调用方从可信上下文注入，不暴露给模型。
- Tool → 领域 Service（同步 Session 边界见 `dependency-rules.md` §5）→ 结果返回 Agent。
- 证据结构复用 `MetricName` / `EvidenceType`（`fact`/`inference`/`assumption`），禁各领域自造。
- 现有 `search_knowledge_base` 闭包工具是既有实现，不重写；新电商 Tool 按上述约定新增。

## 5. 审批域设计（决策 5）

EC-004-B 产出通用模型与状态机；具体业务对象/载荷/执行逻辑留后续业务 EC。

### 5.1 状态机（至少）

```
pending ──► approved ──► executed
   │            │
   ├──► rejected│
   └──► cancelled
                └──► execution_failed（可重试或转人工）
```

- 必选：`pending`、`approved`、`rejected`、`executed`。
- 评估纳入：`cancelled`、`execution_failed`。
- **审批通过 ≠ 执行完成**：审批记录与执行记录分开持久化。

### 5.2 分离的记录

| 记录 | 内容 |
| --- | --- |
| 审批请求 ApprovalRequest | 对象类型、对象 ID、动作、载荷摘要、申请人、owner、创建时间、状态 |
| 审批决策 ApprovalDecision | 审批人、决定、理由、时间（可多条/多级） |
| 执行记录 ExecutionRecord | 关联审批、执行幂等键、执行时间、结果、外部响应摘要、失败原因 |

### 5.3 权限与安全边界

- `owner_id` 来自可信上下文；审批人与申请人权限校验分离。
- 执行前重新校验：审批状态 == approved、授权范围覆盖该动作、数据仍有效、幂等键未执行。
- 幂等：执行记录以幂等键唯一约束，防止重复外部写。
- 审计：所有状态变更留痕，不物理删除审批历史。
- 普通查询 Service 不得调用外部写；执行能力独立成服务。

### 5.4 待定（后续业务 EC）

- ~~审批对象类型枚举、审批载荷结构~~：EC-041 已定（`price_adjust`→`product`、`promotion_publish`→`promotion`，payload 为 `before`/`after` 规范化 JSON + SHA-256）。
- ~~是否支持多级审批 / 会签~~：EC-041 定为单级审批；多级如需要，另立 EC。
- `cancelled` / `execution_failed` 的转移条件与重试策略：EC-041 用 `expired` 与 `failed` 覆盖，`cancelled` 未纳入状态列表。
- ~~审批表的具体字段与索引~~：EC-041 已建表（迁移 `d1f4c7a9e2b6`）。

## 6. 目录组织决策（决策 3）

- 电商新业务：`app/domains/<domain>/` 独立 package。
- 现有模板代码：不整体迁移，按需求渐进适配（例如知识库能力可继续留在 `app/services/`）。
- 跨领域：只依赖公开接口/应用层用例，禁止直连内部 repository。
- 风险：仓库当前是平铺式（`routes/ + services/ + crud.py`），引入 `domains/` 会形成两种风格并存。缓解：在 `domains/README` 或 ADR 中明确“电商领域用 domains，模板遗留保留”，并禁止新代码继续往 `crud.py` 堆电商逻辑。

## 7. 会话策略影响（决策 4）

- 电商领域 Service/Repository 使用同步 SQLModel `Session`。
- Agent/SSE 异步流程调用电商 Service 时，使用短生命周期同步 `Session` + `asyncio.to_thread`，不复用请求级 `AsyncSession`。
- 不扩大同步/异步混用面；全面迁移异步属独立评估。

## 8. 遗留问题收口（EC-004-C，2026-12-02）

| # | 问题 | 结论 | 依据/落地 |
| --- | --- | --- | --- |
| 1 | `collection_runs` 归属 monitoring 后是否移动物理位置 | **不移动**。表定义保留在 `models_ecommerce.py`，仅逻辑归属 monitoring；避免额外迁移 | ADR-002、ADR-006 |
| 2 | `pricing_scenarios` / `pricing_scenario_items` 字段与快照粒度 | 结构由 **EC-040（成本毛利与定价情景计算）** 定义；EC-004 只锁定“独立表 + 成本快照”边界 | ADR-001、EC-040 |
| 3 | Approvals 表结构与审批对象枚举 | **已由 EC-041 落地**：`approval_requests` + `approval_actions`，动作 `price_adjust`/`promotion_publish`，目标 `product`/`promotion`；审批人角色 `User.is_approver` | ADR-005、EC-041 |
| 4 | `product_daily_metrics` 原始事实还是派生聚合 | **原始事实表**：导入/采集写入，聚合与重算在查询/服务层计算，不落派生表 | ADR-006 |
| 5 | 告警规则是否新增表 | **暂不建表**：先用 `collection_runs` 运行结果 + 阈值配置实现；确需规则表时由 EC-044 评估 | ADR-006、EC-044 |
| 6 | 无 tenant 实体 | 接受为**用户级隔离**（`owner_id`）；多主体/团队隔离需单独立项的数据模型变更 | project-map 已知限制 |
| 7 | 检索层不校验 owner | 保留现状（不重写 RAG）；新调用方 Must 自行校验；由测试固化“Service 必须过滤 owner”的反面证据 | dependency-rules §4/§8；`test_owner_isolation.py` |
| 8 | 新电商逻辑回流 `crud.py` | 已建 `app/domains/` 包边界；新增静态检查测试禁止 `crud.py` 出现电商模型 | `test_dependency_direction.py` |
| 9 | `asyncio.to_thread` 跨边界是否可用 | 机制已在真实引擎上验证（独立短生命周期 Session、线程隔离）；阻塞指标由业务 EC 实测 | `test_session_boundary.py` |

## 9. 本阶段不做

- 不建表、不写迁移、不创建空目录。
- 不重写现有 Agent/RAG/SSE/Checkpointer。
- 不迁移模板代码。
- 不改 `product_costs` / `collection_runs` 的物理表结构或位置。
