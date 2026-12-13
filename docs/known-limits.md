# 已知限制与技术债务

## 功能限制

### Demo Adapter（执行层）

**现状**：`DemoExecutionAdapter` 不调用真实外部平台，仅回显期望变更。

**影响**：「审批→执行」场景中，执行结果为模拟回显，商品价格不会真正更新至电商平台。

**生产对接方式**：实现 `ExecutionAdapter` Protocol，注册到 `AdapterRegistry`，替换 Demo Adapter。每个适配器独立验收后启用。

---

### 竞品价格数据源

**现状**：竞品价格通过 CSV 手工导入或 `CsvProvider` 读取本地文件，无自动爬取。

**影响**：竞品价格为手动维护的快照，非实时数据。

**Provider 接口**：`CompetitorPriceProvider` Protocol 已定义，`provider_http.py` 提供受控 HTTP 基类（SSRF 防护、域名白名单、TLS 强制）。接入真实数据源需实现具体 Adapter 并注册。

---

### 进程内限流

**现状**：限流使用进程内滑动窗口（`rate_limit.py`），按客户端 IP 计数。

**影响**：多 worker 部署时，各进程限流计数不共享，实际允许的请求量为单进程上限 × worker 数。

**修复方向**：替换为 Redis 共享计数器，或使用 Nginx / Traefik 的全局限流。

---

### LLM 配额未实现

**现状**：无 LLM 日配额或月配额控制。

**影响**：高频 Agent 调用可能超出 API 用量上限，产生意外费用。

**修复方向**：在 `rate_limit.py` 或 `analysis_agent_service.py` 中按用户/owner 添加 LLM 调用计数器。

---

### 单级审批

**现状**：审批为单级（一人批准即可），无会签或多级流程。

**影响**：不适合需要多人确认的高风险操作。

**扩展方向**：新增 `ApprovalStage` 表，支持有序多级审批，需新 ADR 确认。

---

### 无 tenant 实体

**现状**：租户隔离仅通过 `owner_id`（FK → `user.id`）实现，无独立 tenant 表。

**影响**：不支持团队/组织账号，同一组织多人共享数据需手动处理。

**扩展方向**：引入 `tenant_id` 字段，建立独立 tenant 实体，需全量迁移。

---

### 评测数值断言待补充

**现状**：`evals/cases.py` 中 50 条用例的 `numeric_assertions` 均为空。

**影响**：数值精度门槛（≥85%）无法被当前确定性用例触发。

**修复方向**：绑定真实 demo 数据的确定性数值后补充断言。

---

### LLM Judge 未实现

**现状**：评测全部为确定性断言，无 LLM Judge 辅助打分。

**影响**：工具参数合理性、结论质量等主观维度无法自动评估。

**扩展方向**：在 `evals/runner.py` 的 `run_all_live` 中加入 LLM Judge 调用。

---

## 安全债务

### Git 历史密钥

**现状**：早期提交的 Git 历史中含有旧 API 密钥。

**风险**：历史可被 clone 后扫描。

**必须处理**：部署前执行 `git filter-repo --path <file> --invert-paths` 清理历史，或使用 BFG Repo Cleaner。已轮换的密钥记录在 EC-001 安全审计清单。

> 参考：`plan/completed/01-第1周-盘点与建模/EC-001-安全审计清单.md`

---

### Cookie 安全配置

**现状**：`.env.example` 中 `AUTH_COOKIE_SECURE=false`。

**生产部署**：HTTPS 环境下必须设为 `true`。`AUTH_COOKIE_SAMESITE` 建议保持 `lax`；跨站嵌入场景改为 `none`（需同时开启 `secure`）。

---

### 检索层不校验 owner

**现状**：`retrieval_service.retrieve_chunks` 仅按 `knowledge_base_id` 过滤，不校验 `owner_id`。

**影响**：安全性完全依赖 Router 层的知识库归属校验。新增调用方必须自行校验。

---

## 代码质量债务

### ruff 存量告警

`ruff check` 仍有约 19 个存量告警，均在未修改文件中，不影响功能。建议随各模块迭代逐步清理。

```bash
cd backend
uv run ruff check app/
```

---

### 两种目录风格并存

模板遗留代码（知识库、用户、文档）位于 `app/services/`、`app/api/routes/`、`app/crud.py`；  
电商新业务位于 `app/domains/<domain>/`。  
两种风格长期并存，新电商逻辑不得写入 `crud.py`（由静态测试 `test_dependency_direction.py` 固化）。

---

## 部署前检查项

| 检查项 | 状态 | 操作 |
|---|---|---|
| Git 历史密钥清理 | ⚠️ 未完成 | 执行 `git filter-repo` |
| `SECRET_KEY` 替换 | ⚠️ 需替换 | 生成强随机值 |
| `AUTH_COOKIE_SECURE=true` | ⚠️ 需修改 | HTTPS 部署时 |
| LLM 配额控制 | ⚠️ 未实现 | 按需添加 |
| 进程内限流 → 共享存储 | ⚠️ 未实现 | 多 worker 部署时 |
| Demo Adapter → 真实 Adapter | ⚠️ 需实现 | 对接外部平台时 |
