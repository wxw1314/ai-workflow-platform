# EC-036 交接记录 · 经营分析报告生成与 SSE 事件

> **状态更新（2026-12-08）：EC-036 已通过用户验收并归档**，正式记录见
> [EC-036-完成总结](../completed/04-第4周-经营分析Agent/EC-036-完成总结.md)。本文件保留为执行过程记录。

**日期：** 2026-12-08
**阶段：** Phase 1（单阶段实施）
**状态：** 代码完成，专项测试 97 项通过，SDK 已重新生成，等待用户验收

---

## 已完成工作

### 新建文件

| 文件 | 说明 |
|---|---|
| `backend/app/domains/analysis/report_schemas.py` | 报告 DTO：`AnalysisReport`（query/status/conclusion/metrics/sections/evidence_bundle）、`ReportMetric`、`ReportSection`、`ReportStatus`；复用 EC-030 `EvidenceBundle`；序列化大小上限 100 KB |
| `backend/tests/ecommerce/test_report_schemas.py` | 26 项契约测试 |
| `backend/tests/ecommerce/test_sse_events.py` | 9 项 SSE 事件测试（report 事件、降级、兼容性、系统提示检查） |
| `backend/tests/ecommerce/test_analysis_conversations_api.py` | 4 项会话 API 测试（DELETE ownership/204/404） |
| `frontend/src/routes/_layout/analysis.tsx` | 经营分析 Agent 页面：会话管理（走 SDK）、SSE 解析、结构化报告卡片渲染、停止按钮 |

### 修改文件

| 文件 | 变更 |
|---|---|
| `backend/app/domains/analysis/analysis_agent_service.py` | ① 系统提示增加「输出格式」段，要求模型最终回答输出结构化 JSON 报告；② 新增 `_try_parse_report()`（支持 markdown 围栏剥离，解析失败降级）；③ `stream()` 在 done 前发出 `report` 事件（含 `report.model_dump(mode="json")` 和 `status`），`done` 事件新增 `structured` 字段；④ 报告超 100 KB 时降级不发 report 事件；⑤ 修复既有 `except json.JSONDecodeError, AttributeError` Python 2 语法错误 |
| `backend/app/api/routes/analysis_agent.py` | ① 新增 `DELETE /agent/analysis/conversations/{conversation_id}`（ownership 校验、204）；② **修复既有阻塞性 bug**：`_get_analysis_conversation` 的 `await session.exec(...).first()` 优先级错误（`.first()` 作用在 coroutine 上）导致流式/非流式分析端点全部 500，改为 `(await session.exec(...)).first()` |
| `frontend/src/client/{sdk,types,index}.ts` | 按项目脚本重新生成 OpenAPI SDK：新增 `AnalysisAgentService`（run/stream/list/create/delete 五个方法） |
| `frontend/src/routes/_layout/analysis.tsx` | 会话 CRUD 改用生成的 `AnalysisAgentService`，不再裸 `fetch`；类型改用生成的 `AnalysisConversationPublic` |
| `frontend/src/routeTree.gen.ts` | 注册 `/_layout/analysis` 路由（import、Route 对象、类型接口、LayoutRouteChildren；等价于重新生成的结果） |
| `frontend/src/components/Sidebar/AppSidebar.tsx` | 侧边栏添加「经营分析」入口（BarChart3 图标，/analysis） |

### 设计要点

1. **报告结构化输出**：模型在系统提示约束下输出 JSON 报告（query/status/conclusion/metrics/sections/evidence_bundle）；服务层 `_try_parse_report` 解析并校验，失败降级为纯文本（`done.structured=false`），不阻塞流。
2. **事件兼容**：旧事件（start/token/tool_start/tool_end/done）载荷结构不变；`done` 只新增 `structured` 字段；知识库 Agent 页面不受影响。
3. **推断/事实区分**：`ReportSection(kind="inference")` 必须带 `evidence_ids`；建议（recommendation）纯文本不触发执行。
4. **不完整报告必须说明限制**：`status != complete` 时必须有 `limitation` section。
5. **大小防护**：报告序列化超 100 KB 降级，不进 SSE。
6. **证据绑定**：`evidence_bundle` 存在时校验 sections/metrics 的 evidence_id 引用存在且非 unavailable；当前模型输出 `evidence_bundle: null`，由系统层处理（后续 EC 可接真实证据构造）。

---

## 测试

| 范围 | 命令 | 结果 |
|---|---|---|
| 报告 DTO | `python -m pytest tests/ecommerce/test_report_schemas.py -q` | 26 passed |
| SSE 事件 | `python -m pytest tests/ecommerce/test_sse_events.py -q` | 9 passed |
| Agent Service 回归 | `python -m pytest tests/ecommerce/test_analysis_agent_service.py -q` | 26 passed |
| 会话 API（DELETE） | `python -m pytest tests/ecommerce/test_analysis_conversations_api.py -q` | 4 passed |
| 证据 Schema 回归 | `python -m pytest tests/ecommerce/test_evidence_schemas.py -q` | 34 passed |
| 合计（五个文件合并运行） | `python -m pytest tests/ecommerce/test_analysis_*.py test_sse_events.py test_report_schemas.py test_evidence_schemas.py -q` | **97 passed** |
| Lint | `ruff check`（改动文件） | 通过 |
| 前端 | `npx tsc --noEmit` | 0 errors |
| SDK 生成 | `uv run ... > openapi.json` + `bun run generate-client` | 5 个 AnalysisAgent 端点在 sdk.gen.ts |

全量 `python -m pytest tests -q` 运行显示 49 failed / 182 errors，经 stash 验证为既有 DB 集成测试失败（需要真实数据库连接），与本 EC 改动无关；本 EC 涉及的五个测试文件全部通过。

## 未解决问题

1. **`evidence_bundle` 恒为 null**：模型输出不构造证据包；当前证据引用为占位（`ev-1` 式标识不指向真实 bundle）。完整证据链需要后续 EC 把工具返回映射为 `EvidenceItem` 再装配 bundle。
2. **报告事件在 `done` 之前一次性发出**：无流式分片；超大报告依赖 100 KB 上限降级。
3. **前端 biome lint 有既有告警**：`analysis.tsx` 的 `useEffect` 依赖提示与既有 `knowledge-bases.$knowledgeBaseId.agent.tsx`（5 项）同类，属项目既有状态，非本次引入。

## 已知修复

- **`_get_analysis_conversation` await 优先级 bug（既有，EC-035 引入）**：`await session.exec(...).first()` 中 `.first()` 绑定在 coroutine 上，任何访问分析会话的请求都会抛 `AttributeError`。已改为 `(await session.exec(...)).first()`；此修复使 EC-035 的 `POST /agent/analysis` 和 `/stream` 端点恢复正常（此前实际不可用）。

## 真实 LLM 联调（2026-12-08）

用真实模型 `claude-opus-4-7`（Baiyou 兼容端点）跑了两次端到端 `stream()`：

| 场景 | 结果 |
|---|---|
| 空数据账号（`query_products` total=0） | PASS：`report` 事件发出、`structured=True`、报告解析成功（status=complete，0 指标，2 段落含 limitation） |
| 有数据账号（121 个 demo 商品） | PASS：`report` 事件发出、`structured=True`、解析成功（status=complete，2 指标，2 段落含带 `evidence_ids` 的 inference） |

事件序列均为 `start > tool_start > tool_end > token×N > report > done`，`report` 在 `done` 之前。

联调发现并修复的前端 UX 问题：模型把 JSON 报告逐 token 推送，`report` 事件到达前前端会把原始 JSON 显示给用户。已在 `analysis.tsx` 加 `looksStructured()` 检测，流式期间对 JSON/围栏内容显示「正在生成结构化报告...」占位，`report` 到达后由卡片呈现。

模型输出带 ` ```json ` 围栏，验证了 `_try_parse_report` 的围栏剥离有效。

真实 LLM 联调脚本为临时验证（`/tmp/ec036_live_check.py`），未纳入项目测试套件。

## 浏览器实测反馈与修复（2026-12-08 第二轮）

用户在浏览器点测发现两个问题，均已修复：

### 1. 会话列表嵌套 `<button>` 导致 hydration 报错

`analysis.tsx` 会话行把删除按钮嵌在会话按钮内（`<button>` 套 `<button>`），非法 HTML。改为外层 `<div>` 内并列两个 `<button>`（会话选择 + 删除），删除按钮补 `aria-label`。

### 2. `tool_time_budget` 误拒所有工具调用

问「最近一个月销售最好的商品」时 21 次 `query_product_sales` 全部被拒。根因：`ToolCallGuard.elapsed_seconds` 按 guard 创建后的**墙钟**计时，慢模型每轮推理就把 30 秒预算吃光，工具本身只有毫秒级却被误判超预算。与文档注释「工具累计执行时长预算」不符。

修复：新增 `_executed_seconds` 只累计工具实际执行耗时，预算检查改用 `executed_seconds`；`elapsed_seconds` 保留为墙钟观测属性、不参与预算。修改了既有测试 `test_time_budget_rejects_slow_run`（它把错误行为固化了）并新增 `test_llm_idle_time_does_not_consume_tool_budget` 回归。

### 3. 过程叙述 + JSON 导致报告解析失败

修复 2 后联调发现 `structured=False`：ReAct 多轮的 AI 文本 token 与最终 JSON 拼在同一条消息（`我先查询…我再查…{"query":...}`），`_try_parse_report` 只认纯 JSON 和 ```json 围栏。新增 `_extract_balanced_json()`（识别字符串内花括号/转义）与候选从末尾优先的解析策略，可从前缀叙述中提取报告。新增 5 项解析鲁棒性测试。

### 真实联调复验（修复后）

问「最近一个月销售最好的商品是哪个？」：21 次工具调用全部成功、0 error、`structured=True`、`report` 事件正常发出。

### 仍未解决（工具能力缺口，不属 EC-036 范围）

分析工具只有单商品维度的 `query_product_sales`，没有跨商品销售排名工具。模型只能逐个商品查（本次 21 次），接近 24 次上限，且 120 个商品无法逐一覆盖，只能输出 `partial` 报告。要稳定回答「销售最好的商品」，需在 EC-032 工具层新增聚合排名工具（如 `rank_products_by_sales`），建议单开 EC。

### Langfuse 报错（配置问题，非代码）

`Failed to export spans batch due to timeout`：`LANGFUSE_TRACING_ENABLED=True` 且 public/secret key 已配，但 `LANGFUSE_HOST` 未设置，SDK 默认发往 Langfuse Cloud；若不可达或 key 属自建实例则持续导出失败。不影响分析结果。处理方式：设置 `LANGFUSE_HOST` 或关闭追踪。

### 4. 点击会话无反应，不显示历史

前端点击会话只清了消息列表，从不请求历史；后端也没有读分析会话历史的端点。补齐：

- 后端新增 `GET /agent/analysis/conversations/{conversation_id}/messages`：归属校验后按相同 `thread_id` 读最新 Checkpointer，返回 `{data, count}`；`extract_analysis_messages()` 纯函数把 LangChain 消息转成前端结构，跳过带 `tool_calls` 的中间消息，最终 AI 回复若可解析为报告则带 `report` 字段。
- 前端 `loadMessages()` 调用生成的 SDK 方法，点击会话时加载并还原历史（含报告卡片）；新增 `loadingMessages` 状态与提示。
- SDK 重新生成，新增 `agentReadAnalysisConversationMessages`。
- 测试：新增读历史端点（空/越权/不存在）与 `extract_analysis_messages` 单元测试，共 10 项会话 API 测试通过。

端到端联调：跑一次查询后读 checkpoint，历史返回 `[human, ai(report=yes)]`，报告可还原。

## 下一步

- [x] 后端补 `DELETE /agent/analysis/conversations/{id}` 端点（带 ownership 校验）
- [x] 按项目流程重新生成 OpenAPI SDK，前端切换到 SDK 调用
- [x] 真实 LLM 联调：验证模型按新系统提示输出可解析 JSON 报告（两次 PASS）
- [x] 修复浏览器实测的嵌套 button 与工具时间预算问题
- [x] 补读历史消息端点 + 前端点击会话加载历史（含报告还原）
- [ ] 配置 `LANGFUSE_BASE_URL` 指向用户实例（待用户提供 URL）
- [ ] 用户复验浏览器：会话列表点击/删除/切换还原历史、问「销售最好的商品」不再报错
- [ ] 用户验收后生成完成总结并归档
