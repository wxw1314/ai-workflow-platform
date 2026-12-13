# 架构决策记录（ADR 汇总）

本文件汇总项目关键架构决策。完整记录见 `plan/architecture/architecture-decisions.md`。

---

## ADR-001：商品成本归 products，定价情景归 pricing

**时间**：2026-12-02 | **状态**：已实施

**决策**：`product_costs` 归 `products` 领域，作为商品基础数据的历史版本记录。定价情景（`pricing_scenarios`）归 `pricing` 领域，只读消费 `product_costs`，不写入。

**原因**：成本是商品基础事实；情景是计算时的快照，保证历史结果可追溯可复现。双写会造成所有权模糊。

**落地**：`backend/app/domains/products/`（成本读写）；`backend/app/domains/pricing/`（只读消费）。

---

## ADR-002：采集运行归 monitoring，竞品数据归 competitors

**时间**：2026-12-02 | **状态**：已实施

**决策**：`collection_runs` 逻辑归属 `monitoring`（任务创建、状态、失败信息）。竞品业务数据归 `competitors`。采集完成后，monitoring 通过 competitors 的公开接口写入快照，不直接操作竞品表。

**原因**：职责分离；monitoring 管"采集过程"，competitors 管"竞品事实"。

**落地**：`collection_runs` 物理定义保留在 `models_ecommerce.py`（不做无意义的文件搬迁），逻辑归属 monitoring。`competitor_snapshots.collection_run_id` 外键保留（SET NULL）。

---

## ADR-003：电商领域使用 app/domains/ 独立 package

**时间**：2026-12-02 | **状态**：已实施

**决策**：六个电商领域（products / sales / competitors / pricing / approvals / monitoring）采用 `app/domains/<domain>/` 独立 package，各自维护 schemas / service / repository。模板遗留代码（知识库、用户、文档）不一次性迁移，渐进适配。

**原因**：防止新业务逻辑继续平铺进 `crud.py`；边界清晰，可独立测试。

**代价**：两种目录风格并存。由静态测试 `test_dependency_direction.py` 固化"不得反向依赖"规则。

---

## ADR-004：同步会话优先，异步边界显式隔离

**时间**：2026-12-02 | **状态**：已实施

**决策**：电商 Service 统一使用同步 SQLModel `Session`。Agent / SSE 异步流程调用电商 Service 时，使用短生命周期同步 Session + `asyncio.to_thread`，不复用请求级 `AsyncSession`。

**原因**：全面异步化改动大、风险高；混用不可控。同步边界已由 `test_session_boundary.py` 验证不阻塞事件循环。

**代价**：异步流程内同步 DB 访问有线程开销；全面迁移留独立评估。

---

## ADR-005：审批与执行分离

**时间**：2026-12-02 | **状态**：已实施（EC-041/042）

**决策**：外部写操作（调价、促销发布）须经持久化人工审批。审批记录与执行记录分开持久化；审批通过 ≠ 执行完成。执行前重新校验：审批状态、payload hash（SHA-256）、授权范围、幂等键、数据有效性。

**原因**：防止未授权的外部写；保证可审计、可重试、不重复执行。

**落地**：
- `approval_requests`（状态机）+ `approval_actions`（只追加审计）+ `action_executions`（幂等执行记录）
- 状态流：`pending` → `approved` → `executed`；旁路：`rejected` / `expired` / `failed`
- 执行由 `ExecutionAdapter` Protocol 实现，真实平台对接需替换 Demo Adapter

---

## ADR-006：遗留问题收口（EC-004-C）

**时间**：2026-12-02 | **状态**：已实施

| 问题 | 决策 |
|---|---|
| `collection_runs` 物理位置 | 保留在 `models_ecommerce.py`，不做文件搬迁 |
| `product_daily_metrics` 性质 | 原始事实表，聚合在查询层实时计算，不落派生表 |
| 告警规则是否建表 | EC-044 评估后建表（`monitoring_tasks` / `alerts`） |
| 无 tenant 实体 | 接受为用户级隔离（`owner_id`），多主体隔离需单独立项 |
| 检索层不校验 owner | 保留现状，新调用方自行校验，测试固化反面证据 |

---

## 运行时关键决策（EC-035～EC-057 阶段）

### 边界标记中性化（EC-057）

**问题**：RAG 检索内容中的系统提示边界标记可被伪造，导致 Prompt Injection。

**决策**：在 `knowledge_service.py` 和 `agent_service.py` 中各自维护 `neutralize_boundary_markers()` / `_neutralize_markers()`，拼接前调用。不抽公共模块——`services/` 不能反向依赖 `domains/`，三行字符串替换维护成本低于引入共享层。

### 敏感数值脱敏（EC-057）

**问题**：Agent 工具返回的原始价格、数量、营收属于敏感业务数据，不应直接暴露给 LLM 上下文。

**决策**：
- 价格 → 价格指数（`price ÷ 88 × 100`，保留 2 位小数，基数 88 由配置指定）
- 数量 / 营收 → 固定步长区间（step=10 / step=100）
- 脱敏只作用于工具结果的 `data` 子树；`ok` / `tool` / `error` / `hint` 等结构字段保持原值
- `ToolCallRecord` 同时保留 `result`（脱敏后）和 `raw_data`（原始值，仅内部记录用）

### mock 拦截方式（EC-056）

**问题**：`AnalysisAgentService.__init__` 在实例化时调用 `init_chat_model` 并缓存 `self.chat_model`，patch 模块名对已实例化对象无效。

**决策**：评测执行器实例化 service 后直接替换 `svc.chat_model = mock_chat_model`，确保 `build_graph` 中的 `bind_tools` 返回受控 mock。

### 确定性评测门槛（EC-056）

**决策**：四条硬性门槛（安全失败 0 / 工具选择率 ≥90% / 数值精度率 ≥85% / 整体通过率 ≥80%），安全门槛优先拒绝，不受整体通过率影响。
