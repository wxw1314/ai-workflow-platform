# 监控规则评估 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让监控任务调度器真正评估价格和指标阈值，把越界情况转为告警，并为前端提供友好的结构化阈值表单代替自由 JSON 输入框。

**Architecture:** 新增纯函数式规则评估模块 `rules.py`，从数据库读最近快照/指标后与 `threshold_config` 对比；`scheduler._dispatch` 调用该模块并把结果写进 `result_summary` 和 `raise_alert`；前端用按任务类型切换的结构化表单字段替换自由文本 JSON 输入，提交前序列化为后端已有的 `threshold_config` JSON 格式。

**Tech Stack:** Python 3.14 / SQLModel / APScheduler；React / TanStack Query；现有 `alert_service.raise_alert`、`MonitoringTask`、`CompetitorSnapshot`、`ProductDailyMetric` 模型。

**Spec:** 对话中已确认的设计方案（2026-12-15）

## Global Constraints

- `threshold_config` JSON 结构保持向后兼容：`drop_pct`（数值，百分比整数）、`rise_pct`（仅 price_monitor）、`metric`（仅 metric_monitor：revenue/units_sold/visits/conversion_rate）、`severity`（info/warning/critical，默认 warning）。
- 规则评估失败只 log，不回滚 run 记录（延续 EC-045 "非致命 try/except" 约定）。
- 数据不足（快照 < 2 条、指标 < 2 天）视为"运行成功，数据不足"，不触发告警。
- `result_summary` 最多 500 字符（`MAX_RESULT_SUMMARY` 常量）。
- 前端不改 `threshold_config` 的序列化格式，只改输入方式。
- 不改表结构，不新增迁移，不改 `raise_alert` 现有行为。

## Review Focus

- 竞品从未有过快照（`competitor_snapshots` 表里无该 `competitor_product_id` 的行）→ 应安静跳过，`result_summary` 写"数据不足"。
- 两条快照价格均为 NULL → 无法计算变化率，应安静跳过。
- `threshold_config` 为 `null` / 空字典 / 仅有不相关字段 → 视为"无阈值"，任务正常运行，`result_summary` 写"无阈值配置"。
- 新建任务从未运行过（`last_run_at` 为 NULL）→ 调度器首次触发时不应报错。
- 前端阈值表单字段全空（用户不填）→ 应生成 `threshold_config: null` 而非 `{}`，与后端"无阈值"逻辑对齐。

---

## 文件清单

| 文件 | 操作 | 职责 |
|---|---|---|
| `backend/app/domains/monitoring/rules.py` | 新增 | 纯函数规则评估；返回 `RuleResult` 列表 |
| `backend/app/domains/monitoring/scheduler.py` | 修改（`_dispatch` 函数） | 调用 `rules.evaluate`，把结果写入 summary 和 `raise_alert` |
| `backend/tests/ecommerce/test_monitoring_rules.py` | 新增 | 覆盖价格跌/涨/数据不足/无阈值/指标跌/去重合并 |
| `frontend/src/components/Monitoring/MonitoringTasks.tsx` | 修改（`CreateTaskForm`） | 结构化阈值表单，替换自由 JSON textarea |

---

## Task 1：规则评估核心模块

**Files:**
- Create: `backend/app/domains/monitoring/rules.py`
- Test: `backend/tests/ecommerce/test_monitoring_rules.py`

**Interfaces:**
- Produces:
  ```python
  from dataclasses import dataclass
  from app.domains.monitoring.alert_schemas import AlertSeverity

  @dataclass
  class RuleResult:
      triggered: bool
      rule_key: str          # "price_drop" | "price_rise" | "metric_drop"
      severity: AlertSeverity
      summary: str           # 写入 result_summary 的人读文本
      evidence: dict         # 写入 alert evidence 的原始数值

  def evaluate_price(
      session: Session,
      owner_id: uuid.UUID,
      task_id: uuid.UUID,
      competitor_product_id: uuid.UUID,
      threshold_config: dict | None,
  ) -> list[RuleResult]: ...

  def evaluate_metric(
      session: Session,
      owner_id: uuid.UUID,
      task_id: uuid.UUID,
      product_id: uuid.UUID,
      threshold_config: dict | None,
  ) -> list[RuleResult]: ...
  ```

- [ ] **Step 1：写 `test_price_drop_triggers_alert`**

```python
def test_price_drop_triggers_alert(session, monitoring_task_price):
    # 插入两条快照：旧 price=100.00，新 price=89.00（跌 11%）
    # threshold_config = {"drop_pct": 10, "severity": "warning"}
    results = evaluate_price(
        session=session,
        owner_id=monitoring_task_price.owner_id,
        task_id=monitoring_task_price.id,
        competitor_product_id=monitoring_task_price.target_id,
        threshold_config={"drop_pct": 10, "severity": "warning"},
    )
    assert len(results) == 1
    assert results[0].triggered is True
    assert results[0].rule_key == "price_drop"
    assert results[0].severity == AlertSeverity.warning
    assert "11" in results[0].summary or "11.0" in results[0].summary
```

- [ ] **Step 2：运行确认失败**

```bash
cd backend && python -m pytest tests/ecommerce/test_monitoring_rules.py::test_price_drop_triggers_alert -v
```
预期：ImportError 或 NameError（`rules.py` 不存在）

- [ ] **Step 3：实现 `rules.py` 中的 `evaluate_price`**

逻辑：
1. 按 `competitor_product_id` 和 `owner_id` 取最近两条 `CompetitorSnapshot`，`ORDER BY observed_at DESC LIMIT 2`。
2. 若行数 < 2 或任一 `price` 为 `None`，返回 `[RuleResult(triggered=False, rule_key="price_data", severity=AlertSeverity.info, summary="数据不足，跳过评估", evidence={})]`。
3. 计算 `change_pct = (new_price - old_price) / old_price * 100`（保留一位小数）。
4. 读 `threshold_config`：若为 `None` 或空字典，返回 `[RuleResult(triggered=False, ..., summary="无阈值配置", evidence={})]`。
5. 若 `drop_pct` 有值且 `change_pct <= -drop_pct`，追加 triggered=True 的 price_drop RuleResult；若 `rise_pct` 有值且 `change_pct >= rise_pct`，追加 price_rise RuleResult。
6. evidence 写 `{"old_price": str(old), "new_price": str(new), "change_pct": change_pct, "observed_at": str(new_snapshot.observed_at)}`。

- [ ] **Step 4：运行确认通过**

```bash
cd backend && python -m pytest tests/ecommerce/test_monitoring_rules.py::test_price_drop_triggers_alert -v
```
预期：PASS

- [ ] **Step 5：补充价格监控的其余测试**

```python
def test_price_rise_triggers_alert(...)      # 涨幅超 rise_pct 触发 price_rise
def test_price_no_trigger_within_threshold(...)  # 跌 3%，阈值 10%，不触发
def test_price_insufficient_data(...)        # 只有 1 条快照，triggered=False，summary 含"数据不足"
def test_price_null_threshold(...)           # threshold_config=None，triggered=False，summary 含"无阈值"
def test_price_null_price_field(...)         # 快照 price 字段为 None，triggered=False
```

- [ ] **Step 6：实现 `evaluate_metric`**

逻辑（结构同 price，读 `ProductDailyMetric`）：
1. 按 `product_id` 和 `owner_id` 取最近两行，`ORDER BY metric_date DESC LIMIT 2`。
2. 读 `threshold_config["metric"]`，支持 revenue/units_sold/visits/conversion_rate；字段不在支持列表中按"无阈值"处理。
3. 读对应字段值，任一为 `None` 则"数据不足"。
4. 计算 `change_pct`，与 `drop_pct` 对比，逻辑同 price_drop。
5. rule_key = `"metric_drop"`，evidence 写指标名、前值、现值、变化率、日期。

- [ ] **Step 7：补充指标监控测试**

```python
def test_metric_revenue_drop_triggers(...)   # revenue 跌超阈值
def test_metric_no_drop(...)                 # revenue 跌幅未超阈值
def test_metric_insufficient_data(...)       # 只有 1 天数据
def test_metric_unsupported_field(...)       # metric="unknown_field"，triggered=False
```

- [ ] **Step 8：运行全部新增测试**

```bash
cd backend && python -m pytest tests/ecommerce/test_monitoring_rules.py -v
```
预期：全部 PASS

- [ ] **Step 9：Commit**

```bash
git add backend/app/domains/monitoring/rules.py backend/tests/ecommerce/test_monitoring_rules.py
git commit -m "feat(monitoring): add rule evaluation module for price and metric monitors"
```

---

## Task 2：调度器接入规则评估

**Files:**
- Modify: `backend/app/domains/monitoring/scheduler.py`（`_dispatch` 函数，第 40–90 行）

**Interfaces:**
- Consumes: `rules.evaluate_price`、`rules.evaluate_metric`、`alert_service.raise_alert`、`alert_schemas.AlertCreate`
- Produces: `result_summary` 写入实际内容；`raise_alert` 在越界时被调用

- [ ] **Step 1：写集成测试 `test_dispatch_raises_alert_on_price_drop`**

```python
# tests/ecommerce/test_monitoring_rules.py 追加
def test_dispatch_raises_alert_on_price_drop(session, monitoring_task_price):
    # 插两条快照（跌 20%，阈值 10%）
    # 调用 asyncio.run(scheduler._dispatch(task_id, session_factory))
    # 验证 alerts 表出现一条 rule_key="price_drop" 的告警
    alerts = session.exec(select(Alert).where(Alert.task_id == monitoring_task_price.id)).all()
    assert len(alerts) == 1
    assert alerts[0].rule_key == "price_drop"
```

- [ ] **Step 2：运行确认失败**

```bash
cd backend && python -m pytest tests/ecommerce/test_monitoring_rules.py::test_dispatch_raises_alert_on_price_drop -v
```
预期：FAIL（alerts 表为空）

- [ ] **Step 3：修改 `scheduler._dispatch` 接入规则评估**

在 `finish_run` 之后（告警评估现有占位位置）替换为：
```python
from app.domains.monitoring import rules as monitoring_rules
from app.domains.monitoring.alert_service import raise_alert
from app.domains.monitoring.alert_schemas import AlertCreate

results = []
if task.task_type == MonitoringTaskType.price_monitor:
    results = monitoring_rules.evaluate_price(
        session=session,
        owner_id=owner_id,
        task_id=task_id,
        competitor_product_id=task.target_id,
        threshold_config=task.threshold_config,
    )
elif task.task_type == MonitoringTaskType.metric_monitor:
    results = monitoring_rules.evaluate_metric(
        session=session,
        owner_id=owner_id,
        task_id=task_id,
        product_id=task.target_id,
        threshold_config=task.threshold_config,
    )

triggered = [r for r in results if r.triggered]
summary_parts = [r.summary for r in results]
for r in triggered:
    raise_alert(session=session, owner_id=owner_id, data=AlertCreate(
        task_id=task_id,
        rule_key=r.rule_key,
        severity=r.severity,
        evidence=r.evidence,
    ))
result_summary = "; ".join(summary_parts) or "ok"
```
然后把已有 `finish_run` 调用的 `result_summary` 参数改用 `result_summary` 变量。

- [ ] **Step 4：运行集成测试确认通过**

```bash
cd backend && python -m pytest tests/ecommerce/test_monitoring_rules.py -v
```
预期：全部 PASS

- [ ] **Step 5：回归全量测试**

```bash
cd backend && python -m pytest tests/ecommerce/ -q
```
预期：已有测试无新增 FAIL

- [ ] **Step 6：Commit**

```bash
git add backend/app/domains/monitoring/scheduler.py backend/tests/ecommerce/test_monitoring_rules.py
git commit -m "feat(monitoring): wire rule evaluation into scheduler dispatch"
```

---

## Task 3：前端结构化阈值表单

**Files:**
- Modify: `frontend/src/components/Monitoring/MonitoringTasks.tsx`（`CreateTaskForm` 组件）
- Test: `frontend/tests/unit/monitoring/MonitoringTasksCreate.test.tsx`

**说明：** 把自由文本 JSON `<textarea>` 替换为按任务类型切换的结构化字段，提交时序列化为 `threshold_config`。用户完全不填则生成 `null`。

**price_monitor 字段：**
- 价格跌幅触发（%，整数，可空，label: "价格下跌触发阈值（%）"，placeholder: "如 10 表示跌超 10% 触发"）
- 价格涨幅触发（%，整数，可空，label: "价格上涨触发阈值（%）"，placeholder: "如 20 表示涨超 20% 触发"）
- 告警级别（select，info/warning/critical，label: "告警级别"，默认 warning）

**metric_monitor 字段：**
- 监控指标（select，label: "监控指标"，选项: 收入/销量/访客数/转化率，value: revenue/units_sold/visits/conversion_rate）
- 跌幅触发（%，整数，可空，label: "下跌触发阈值（%）"，placeholder: "如 20 表示环比跌超 20% 触发"）
- 告警级别（select，同上）

**序列化规则：**
- 有效字段全空 → `threshold_config = null`
- 否则 → `{ drop_pct, rise_pct, metric, severity }` 只包含非空字段

- [ ] **Step 1：补充测试**

在 `MonitoringTasksCreate.test.tsx` 追加：

```typescript
it("价格监控阈值字段序列化为正确的 threshold_config", async () => {
  // 展开表单，选 price_monitor，填 drop_pct=10、severity=critical
  // 点保存，验证 create 被调用时 body.threshold_config == { drop_pct: 10, severity: "critical" }
  // rise_pct 未填，不出现在对象里
})

it("经营指标监控阈值全空时 threshold_config 为 null", async () => {
  // 展开表单，选 metric_monitor，不填任何阈值字段
  // 点保存（填了名称/目标/频率），验证 body.threshold_config == null
})
```

- [ ] **Step 2：运行确认失败**

```bash
cd frontend && bunx vitest run tests/unit/monitoring/MonitoringTasksCreate.test.tsx
```
预期：新增两个测试 FAIL

- [ ] **Step 3：替换 `CreateTaskForm` 中的阈值部分**

删除现有 `thresholdRaw` state 和 JSON `<textarea>`，加入按 `taskType` 条件渲染的结构化字段：

```typescript
// price_monitor 字段
const [dropPct, setDropPct] = useState("")
const [risePct, setRisePct] = useState("")
const [severity, setSeverity] = useState<"info" | "warning" | "critical">("warning")

// metric_monitor 字段
const [metric, setMetric] = useState<"revenue" | "units_sold" | "visits" | "conversion_rate">("revenue")
const [metricDropPct, setMetricDropPct] = useState("")

// 切换任务类型时重置阈值字段（taskType onChange 中追加）
setDropPct(""); setRisePct(""); setMetricDropPct(""); setSeverity("warning")
```

序列化函数（在 `handleSubmit` 中调用，替换原 JSON.parse 逻辑）：
```typescript
function buildThresholdConfig(): Record<string, unknown> | null {
  if (taskType === "price_monitor") {
    const dp = dropPct.trim() ? Number(dropPct) : null
    const rp = risePct.trim() ? Number(risePct) : null
    if (dp === null && rp === null) return null
    return { ...(dp !== null && { drop_pct: dp }), ...(rp !== null && { rise_pct: rp }), severity }
  }
  const dp = metricDropPct.trim() ? Number(metricDropPct) : null
  if (dp === null) return null
  return { metric, drop_pct: dp, severity }
}
```

**JSX 结构（price_monitor 展示的字段）：**

```tsx
{taskType === "price_monitor" && (
  <>
    <div className="flex flex-col gap-1">
      <label htmlFor="threshold-drop-pct">价格下跌触发阈值（%）</label>
      <input id="threshold-drop-pct" type="text" inputMode="numeric"
        className="rounded border bg-background p-2"
        placeholder="如 10 表示跌超 10% 触发"
        value={dropPct} onChange={e => setDropPct(e.target.value)} />
    </div>
    <div className="flex flex-col gap-1">
      <label htmlFor="threshold-rise-pct">价格上涨触发阈值（%）</label>
      <input id="threshold-rise-pct" type="text" inputMode="numeric"
        className="rounded border bg-background p-2"
        placeholder="如 20 表示涨超 20% 触发"
        value={risePct} onChange={e => setRisePct(e.target.value)} />
    </div>
  </>
)}
{taskType === "metric_monitor" && (
  <>
    <div className="flex flex-col gap-1">
      <label htmlFor="threshold-metric">监控指标</label>
      <select id="threshold-metric" className="rounded border bg-background p-2"
        value={metric} onChange={e => setMetric(e.target.value as typeof metric)}>
        <option value="revenue">收入</option>
        <option value="units_sold">销量</option>
        <option value="visits">访客数</option>
        <option value="conversion_rate">转化率</option>
      </select>
    </div>
    <div className="flex flex-col gap-1">
      <label htmlFor="threshold-metric-drop">下跌触发阈值（%）</label>
      <input id="threshold-metric-drop" type="text" inputMode="numeric"
        className="rounded border bg-background p-2"
        placeholder="如 20 表示环比跌超 20% 触发"
        value={metricDropPct} onChange={e => setMetricDropPct(e.target.value)} />
    </div>
  </>
)}
<div className="flex flex-col gap-1">
  <label htmlFor="threshold-severity">告警级别</label>
  <select id="threshold-severity" className="rounded border bg-background p-2"
    value={severity} onChange={e => setSeverity(e.target.value as typeof severity)}>
    <option value="info">提示</option>
    <option value="warning">警告</option>
    <option value="critical">严重</option>
  </select>
</div>
```

- [ ] **Step 4：删除旧 JSON 校验逻辑**

`handleSubmit` 中移除 `thresholdRaw` 相关的 JSON.parse 和 fieldError 分支，改为调用 `buildThresholdConfig()`。

- [ ] **Step 5：运行测试确认通过**

```bash
cd frontend && bunx vitest run tests/unit/monitoring/MonitoringTasksCreate.test.tsx
```
预期：全部 PASS

- [ ] **Step 6：类型检查**

```bash
cd frontend && bunx tsc --noEmit
```
预期：无新增错误

- [ ] **Step 7：Commit**

```bash
git add frontend/src/components/Monitoring/MonitoringTasks.tsx frontend/tests/unit/monitoring/MonitoringTasksCreate.test.tsx
git commit -m "feat(monitoring): replace JSON textarea with structured threshold form fields"
```

---

## 自检

**Spec 覆盖：**
- ✅ price_monitor 评估（Task 1 + Task 2）
- ✅ metric_monitor 评估（Task 1 + Task 2）
- ✅ 数据不足不误报（Task 1 test_price_insufficient_data / test_metric_insufficient_data）
- ✅ 无阈值安静跳过（Task 1 test_price_null_threshold）
- ✅ result_summary 写实际内容（Task 2 _dispatch 修改）
- ✅ 前端结构化表单（Task 3）
- ✅ 全空阈值生成 null（Task 3 Step 1 第二个测试）

**Review Focus 覆盖：**
- ✅ 无快照 → Task 1 test_price_insufficient_data
- ✅ 价格均 NULL → Task 1 test_price_null_price_field
- ✅ threshold_config 为 null → Task 1 test_price_null_threshold
- ✅ 首次运行 last_run_at=NULL → 不影响 rules.py（不读该字段）
- ✅ 前端全空 → Task 3 Step 1 第二个测试
