# 演示指南与面试脚本

## 演示数据说明

所有演示数据通过 seed 脚本生成，标记为 `is_demo=True` / `source_type=demo`，不影响真实业务数据。

### 生成演示数据

```bash
cd backend

# 生成商品、订单、日指标、库存、促销（约 30 种商品，90 天历史）
uv run python scripts/seed_demo_dataset.py

# 生成竞品与价格快照（约 10 个竞品，60 天价格历史）
uv run python scripts/seed_demo_competitors.py

# 重置后重新生成（仅 development 环境）
uv run python scripts/seed_demo_dataset.py --reset
uv run python scripts/seed_demo_competitors.py --reset
```

### 模拟数据边界

| 数据类型 | 实际状态 | 说明 |
|---|---|---|
| 竞品价格 | Demo 数据，非实时抓取 | Provider 接口为 Demo Adapter（`DemoExecutionAdapter`），不调用真实外部平台 |
| 外部调价/促销执行 | Demo Adapter，仅回显变更 | 执行不写入真实电商平台，详见 `docs/known-limits.md` |
| LLM 分析结果 | 调用真实 LLM API | 结果随模型版本和输入变化 |
| 销售指标 | Seed 生成的确定性演示数据 | 基于固定随机种子，可重复生成 |

**演示时请说明**：本系统使用模拟数据演示流程，真实平台对接需替换 Provider 和 ExecutionAdapter。

---

## 场景一：销量下降分析

**目标**：展示 Agent 如何诊断某商品销量下滑，调用工具获取数据，生成分析报告。

### 前提

- 已生成演示数据（`seed_demo_dataset.py`）。
- 登录系统，进入「经营分析」页面。

### 操作步骤

1. 在 Agent 对话框输入：

   ```
   最近两周，哪些商品销量下降最明显？可能的原因是什么？
   ```

2. 观察 SSE 流式输出：
   - `tool_start`：Agent 调用 `get_product_performance`（近期排名对比）
   - `tool_start`：Agent 调用 `get_sales_trends`（趋势数据）
   - `token`：LLM 生成分析推理过程
   - `report`：结构化分析报告（`status: complete`，含 limitations 段落）

3. 核对报告结构：
   - 销量变化数据（来自 `sales_stats` 服务）
   - 推理链（why 段落）
   - 限制说明（limitations：模拟数据、无实时流量来源）

### API 验证（可选）

```bash
# 创建对话
curl -s -X POST http://localhost:8000/api/v1/agent/analysis/conversations \
  -H "Content-Type: application/json" \
  -b "access_token=<YOUR_TOKEN>" | jq .

# 发起流式分析（替换 conversation_id）
curl -s -X POST http://localhost:8000/api/v1/agent/analysis/stream \
  -H "Content-Type: application/json" \
  -b "access_token=<YOUR_TOKEN>" \
  -d '{"conversation_id": "<CONV_ID>", "message": "最近两周哪些商品销量下降最明显？"}' \
  --no-buffer
```

---

## 场景二：竞品降价响应

**目标**：展示竞品价格变化分析与价差计算，Agent 结合自有定价给出响应建议。

### 前提

- 已生成演示竞品数据（`seed_demo_competitors.py`）。
- 进入「竞品监控」页面。

### 操作步骤

1. **查看竞品价格变化**：
   - 在「竞品监控」页面选择任意竞品商品。
   - 查看价格历史趋势图，确认存在价格下降点。

2. **查看价差分析**：
   - 选择已关联自有商品的竞品，查看「价差分析」面板。
   - 确认显示：自有标价 vs 竞品最新价，价差绝对值与百分比。

3. **在 Agent 中询问**：

   ```
   竞品近期有降价行为吗？我们目前的定价竞争力如何？
   ```

4. 观察 Agent 调用 `get_competitor_prices` 和 `get_pricing_suggestion` 工具。

### API 验证（可选）

```bash
# 获取竞品商品价格变化
curl -s http://localhost:8000/api/v1/competitor-products/<ID>/price-change \
  -b "access_token=<YOUR_TOKEN>" | jq .

# 获取自有商品价差
curl -s http://localhost:8000/api/v1/products/<ID>/price-gap \
  -b "access_token=<YOUR_TOKEN>" | jq .
```

---

## 场景三：定价试算

**目标**：展示成本毛利试算、候选售价情景，透明口径与风险说明。

### 前提

- 演示商品数据已生成（包含 `product_costs` 和 `pricing_fee_configs`）。
- 进入「定价建议」页面。

### 操作步骤

1. 在「定价建议」页面选择任意商品。

2. 确认页面显示：
   - 当前成本（生效版本，含数据时间）
   - 平台费用口径（来自 `pricing_fee_configs`）
   - 候选价格情景（保本价、目标毛利价、建议价）
   - 毛利率与底线比较
   - 风险说明（成本数据时效、费率版本等）

3. **说明口径**（面试重点）：
   - 成本取 `product_costs` 中当前生效版本（`effective_to IS NULL`）。
   - 费率取 `pricing_fee_configs` 中生效版本。
   - 价格情景计算为 Decimal 精度（ROUND_HALF_UP），不用 float。

### API 验证（可选）

```bash
curl -s -X POST http://localhost:8000/api/v1/pricing/preview \
  -H "Content-Type: application/json" \
  -b "access_token=<YOUR_TOKEN>" \
  -d '{"product_id": "<PRODUCT_ID>"}' | jq .
```

---

## 场景四：审批 → 执行 → 审计链

**目标**：展示人工审批闭环——提交调价申请、审批人批准、受控执行、审计日志查询。

### 前提

- 存在两个账号：申请人（普通用户）+ 审批人（`is_approver=True`）。
- 进入「审批中心」页面。

### 操作步骤

1. **提交调价审批**（申请人）：
   - 在「定价建议」页面，选择商品，点击「提交调价申请」。
   - 填写目标价格，确认 `before` / `after` payload 显示正确。
   - 提交后状态变为 `pending`。

2. **审批人批准**（切换审批人账号）：
   - 在「审批中心」查看待审批请求。
   - 确认 payload 内容与数据时间，点击「批准」。
   - 状态变为 `approved`，页面显示有效期提示。

3. **执行**（申请人）：
   - 回到「审批中心」，找到已批准请求，点击「执行」。
   - 执行前系统重新校验：审批状态 == approved，payload hash 未变，幂等键未执行。
   - 状态变为 `executed`，显示执行结果（Demo Adapter 回显变更，不写外部平台）。

4. **查看审计日志**：
   - 在「审批中心」查看该请求的操作历史（`approval_actions`）。
   - 确认审计链完整：创建 → 审批 → 执行，每步含时间戳与操作人。

### 安全验证点（面试重点说明）

| 安全控制 | 验证方式 |
|---|---|
| 自审批拒绝 | 申请人不能审批自己提交的请求（返回 403） |
| 未审批不能执行 | pending / rejected 状态执行返回 409 |
| Payload 防篡改 | hash 校验：修改 payload 后执行返回 422 |
| 幂等键防重复 | 同一幂等键第二次执行返回 409 |
| 过期自动失效 | 超过有效期的 approved 请求执行返回 409 |

### API 验证（可选）

```bash
# 创建审批请求
curl -s -X POST http://localhost:8000/api/v1/approvals/requests \
  -H "Content-Type: application/json" \
  -b "access_token=<APPLICANT_TOKEN>" \
  -d '{
    "action_type": "price_adjust",
    "target_type": "product",
    "target_id": "<PRODUCT_ID>",
    "payload": {"before": {"price": "99.00"}, "after": {"price": "89.00"}}
  }' | jq .

# 审批人批准（替换 request_id）
curl -s -X POST http://localhost:8000/api/v1/approvals/requests/<ID>/approve \
  -H "Content-Type: application/json" \
  -b "access_token=<APPROVER_TOKEN>" \
  -d '{"comment": "同意调价"}' | jq .

# 执行（替换 request_id）
curl -s -X POST http://localhost:8000/api/v1/approvals/requests/<ID>/execute \
  -H "Content-Type: application/json" \
  -b "access_token=<APPLICANT_TOKEN>" \
  -d '{"idempotency_key": "demo-exec-001"}' | jq .

# 查看审计链
curl -s http://localhost:8000/api/v1/approvals/requests/<ID>/actions \
  -b "access_token=<YOUR_TOKEN>" | jq .
```

---

## 演示注意事项

1. **说明模拟数据**：每个场景开始时，主动说明数据来源（seed 脚本 / Demo Adapter），不用剪辑掩盖。
2. **展示限制透明度**：`analysis report` 的 `limitations` 段落是刻意设计的，表示系统诚实呈现数据边界。
3. **审批场景不跳过**：完整走完「提交→批准→执行→审计」四步，这是项目的核心安全设计，值得详细展示。
4. **数值脱敏说明**：Agent 返回的价格为「价格指数」（非原始价格），数量和营收为区间，这是有意的隐私保护设计。

## 补充近期随机演示数据

已有基准数据不重置，需补充最近日期的销量与竞品价格时，在 `backend/` 目录运行：

```bash
# 预览：在事务内生成后回滚，不提交数据。
uv run python -m scripts.refresh_demo_data

# 提交：仅追加配置账号下的演示数据。
uv run python -m scripts.refresh_demo_data --apply
```

默认最近 30 天，可传 `--days`（1～90）和 `--seed`。同一商品、日期和种子生成结果可复现，已有日指标或订单的日期会跳过，重复执行不会覆盖历史。随机销量与收入由新增模拟订单汇总；已有真实商品、其他用户数据不修改。竞品仅追加模拟价格快照，新记录同时设置 `is_demo=True`、`source_type=demo`。

2026-12-16 实际更新：120 个自有演示商品，新增 21,566 笔订单／明细、3,600 条日指标、96,850 件模拟销量；10 个竞品商品新增 300 条价格快照。业务日期为 2026-11-17～2026-12-16，数据库只读核验订单与日指标不一致数量为 0。数值均为演示数据，不代表平台实际经营情况。
