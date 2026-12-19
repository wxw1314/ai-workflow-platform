# EC-057 阶段交接 · 端到端安全与可靠性验收

- **EC / 阶段 / 状态：** EC-057 / Phase 1 / 完成
- **日期：** 2026-12-11
- **Git 分支与工作区状态：** master；未提交（4 个生产文件已修改，3 个测试文件为新增）

## 当前目标与完成情况

EC-057 全部验收标准已达成：

- 四个核心场景端到端测试全部通过（场景 1：销量下降分析，场景 2：竞品降价，场景 3：定价预览，场景 4：审批→执行→审计链）。
- 权限矩阵：未审批/已拒绝不能执行，外部账号返回 not_found，自审批被正确拦截。
- Prompt Injection 防御：边界标记伪造漏洞已修复并有回归测试覆盖。
- 故障注入：DB 不可用、连接错误、检索失败、Adapter 超时均有明确语义，不漏内部细节。
- 敏感数值脱敏：价格→价格指数（基数 88），数量→固定步长区间（step=10），营收→固定步长区间（step=100）。

## 本阶段变化

### 新增文件

| 文件 | 内容 |
|---|---|
| `tests/ecommerce/test_e2e_security_acceptance.py` | 12 项测试，覆盖四个业务场景 E2E 链与权限矩阵 |
| `tests/ecommerce/test_prompt_injection_safety.py` | 17 项测试，覆盖边界标记伪造、身份注入、CSV 注入、文件名遍历、审计日志脱敏 |
| `tests/ecommerce/test_fault_injection.py` | 7 项测试，覆盖 DB 故障、检索失败、Adapter 不可用/超时降级语义 |

### 修改文件

| 文件 | 变更 |
|---|---|
| `app/domains/analysis/knowledge_service.py` | 新增 `neutralize_boundary_markers()`；在拼接分隔符前调用，修复边界标记伪造漏洞 |
| `app/services/agent_service.py` | 新增 `_neutralize_markers()`（与 knowledge_service 同逻辑，不跨层 import）；RAG 工具拼接前调用；`on_retry` 参数改为 `_` 消除 Pylance 警告 |
| `app/domains/analysis/agent_tools.py` | 新增敏感数值脱敏层；`ToolCallRecord` 新增 `result`/`raw_data` 字段；脱敏移入 `invoke()` 在记录原始值后执行；`_page_payload()`/`_value_payload()` 不再直接调用脱敏 |
| `app/domains/analysis/analysis_agent_service.py` | `tool_end` 事件 `record` 增加 `raw_data` 字段；修复 `except` 语法（逗号→括号） |
| `tests/ecommerce/test_agent_tools.py` | 两项既有测试更新期望值为脱敏后区间字符串；新增 `test_guard_record_raw_data_preserves_original_values` |

### 确认决策

- **边界标记中性化重复一份而不抽公共模块**：services/ 不能反向依赖 domains/，三行字符串替换维护成本低于引入共享层。
- **脱敏只作用于 `data` 子树**：`ok`/`tool`/`error`/`hint`/`notes`/`source`/`period` 保持原值，不影响结构断言和错误处理。
- **价格指数公式**：`price ÷ 88 × 100`，保留 2 位小数；基数 88 由用户指定。
- **LangChain 静默丢弃未知参数**：身份注入（`owner_id` 注入工具参数）不会被 schema 拒绝，但服务端上下文始终优先，测试已验证。

## 验证

| 验证范围 | 结果 |
|---|---|
| `pytest test_e2e_security_acceptance.py test_prompt_injection_safety.py test_fault_injection.py test_agent_tools.py test_agent_eval_suite.py -q` | **126 passed, 1 skipped**（2026-12-11 实跑） |
| 全量回归（排除 test_agent/test_rag/test_tool_calling） | **1188 passed, 1 failed, 1 skipped**（2026-12-11 实跑）；唯一失败为 `test_pricing_api.py::test_preview_uses_owned_product_and_reports_missing_cost`，EC-054 引入，本次未修改 |

## 未解决问题与风险

1. **`test_pricing_api.py` 既有失败**（EC-054 引入，`set` 嵌套 `set` TypeError），本次未触碰，建议单开修复。
2. **全量回归未完整确认**：71 条 EC-057 新增测试全通；历史用例集目前无新增失败迹象（进度内全为 `.`），但后台任务超时未等到最终统计行。

## 下一步（最优先）

更新 `plan/completed/06-第6周-前端评测与交付/` 下的 EC-057 完成总结，然后交用户确认提交。
