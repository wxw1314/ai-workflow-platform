# 经营分析 Agent 敏感数据脱敏与反脱敏设计

- **日期：** 2026-12-17
- **范围：** 经营分析 Agent（`backend/app/domains/analysis/`）、新增退款率 / 毛利安全垫查询能力
- **状态：** 待用户批准

## 1. 目标与原因

把真实 SKU、绝对金额、成本、退款金额、库存数量、折扣数值、GMV/订单/销量等在进入 LLM 上下文之前，由服务端替换为别名、指数或档位。LLM 只看脱敏数据完成分析；模型输出回到用户时，由服务端用本轮工具原始结果回填真实 SKU 和真实数值。LLM 全程看不到真实值，用户侧的结构化数据（报告证据、指标、工具结果面板）仍是真实值。

已确认的决定：

1. 反脱敏方式：**服务端水合（方案 A）**。模型只引用证据 ID、别名和档位；真实值由服务端回填，正文叙述里不出现模型写的具体数字。
2. ROI 指标**本次不做**（数据模型没有投放数据，用户确认去掉）。
3. 只脱敏 SKU 别名和数字档位；商品标题、竞品名称、仓库名称不脱敏。
4. 退款率、毛利安全垫本次一起补工具和数据；流量结构本次不做。

## 2. 考虑过的方案

### 2.1 反脱敏

- **方案 A 服务端水合（已选）**：工具结果给模型脱敏版；证据包、指标值、正文里的 SKU 别名由服务端用原始数据替换。模型写不了具体数字，正文只能定性表述。改造成本集中在证据重建与报告合成两处，不依赖模型遵守格式。
- **方案 B 占位符回填（未选）**：模型在正文写 `{{退款率}}`，服务端替换。正文能带数字，但依赖模型严格遵守占位符约定，漏写/写错会把花括号暴露给用户，测试面更大。

### 2.2 脱敏发生的层次

- **在 ToolCallGuard 里按工具和来源做 schema 感知的转换（已选）**：所有工具结果都经过同一个守卫，原始值已经在这里保留；按 `(tool_name, source)` 分派转换器，与 `report_evidence._items_for` 的模式一致，避免按键名猜测误伤。
- **在各工具内部各自脱敏（未选）**：重复代码，容易漏一个工具。

## 3. 脱敏规则

阈值、指数基数集中在新模块 `app/domains/analysis/masking_policy.py`，所有档位缺数据一律 `unknown`，不补 0。

| 数据 | 模型看到 | 说明 |
|---|---|---|
| SKU | 别名 `s_` + 8 位十六进制 | `HMAC-SHA256(租户密钥, 真实SKU)` 截断。碰撞时扩展长度再存映射表 |
| 自有售价 / 成本单价 | 不传成本；价格给指数（基数 88 元 = 100，沿用现有） | 现有 `_PRICE_KEYS` 逻辑保留 |
| 竞品价格 / 划线价 / 价差 | 价格指数 | 沿用现有；划线价也按同一基数转指数 |
| GMV（净销售额）、订单数、销量、访客数 | 指数（1000 元 / 100 单 / 100 件 / 1000 访客 = 100）+ 环比档位 | 指数固定基数，跨商品可比；环比档位 `drop_over_20` / `drop_5_to_20` / `flat` / `rise_5_to_20` / `rise_over_20`，20% 为阈值 |
| 变化率（compare 工具） | 环比档位，不传精确变化率 | 精确变化率由证据回填给用户 |
| 转化率变化 | 档位 + 方向 | **由服务端用原始值计算**（见 §5），不让模型用不同基数的指数相除 |
| 退款金额 | 不传；给退款率档位 + 趋势 | 口径见 §6.1 |
| 成本、毛利 | 不传；给毛利安全垫档位 | 口径见 §6.2 |
| 库存数量 | 给库存健康度 | 可售天数 = 当前库存 / 近 28 天日均销量；档位 `out_of_stock` / `critical` / `low` / `healthy` / `overstock` / `unknown`；窗口以 `as_of`（默认当前时刻）为锚，日均销量取 `product_daily_metrics.units_sold`，缺失日不算 0，有效天数不足 → `unknown` |
| 促销折扣值 | 类型 + 折扣档位 | 不传 `discount_value` 原值；`percent_off` 按折换算成折扣百分比档，`fixed_amount` 相对标价换算百分比档，无标价 → `unknown` |
| 竞品评分 / 评价数 | 不脱敏（公开信息） | 自定调用 |
| 促销名称、促销描述 | 名称保留；描述不传给模型 | 名称可能含"满 300 减 50"之类的数值，这是已知残留风险，本次按用户"不扩展脱敏范围"处理 |
| 商品标题、竞品名称、仓库名称 | 不脱敏 | 用户已确认 |

**模型回传别名的处理**：`query_products` 等工具的 `sku` 参数接受别名；工具层在查询前通过当前租户的别名映射表解析回真实 SKU。对外 SSE 的 `tool_start` 参数和 `tool_end` 展示同样把别名换成真实 SKU。

## 4. 服务端水合与持久化

### 4.1 单轮内

1. `ToolCallGuard._invoke()` 保留**裁剪后、脱敏前**的完整 payload（含 `source`、`data`、`period` 等）用于证据重建；`raw_data`（仅 `data` 子树）继续给前端展示。
2. 写入本轮揭示表 `RevealEntry`：`evidence_id` / `metric` / `alias` → 真实值、单位、币种、真实 SKU。
3. 对裁剪后的 payload 调用 schema 感知的脱敏器，得到给模型的文本。模型只看到别名、指数、档位和 `evidence_ids`。
4. **计算类工具**的输出统一包成 `{"source": "computation.<name>", "data": <result>, ...}`，与查询工具同构，脱敏器和证据重建按 `tool_name` 分派。
5. `report_evidence.finalize_report` 不再从脱敏后的 `ToolMessage` 取证据值，改为用本轮揭示表 + 脱敏前 payload 重建证据项；证据项给用户，值为真实数值、单位为真实单位。`price_index` 证据保留现有口径。

### 4.2 正文和指标反脱敏

- 结构化指标：模型带 `evidence_id` 的指标，`value` / `unit` / `currency` 由服务端从证据项取真实值覆盖；模型自填的裸数字指标（无 `evidence_id`）降级或丢弃，不允许进入用户可见指标。
- 正文 `conclusion` / `sections[].text`：正则替换 `s_[0-9a-f]{8,}` 为真实 SKU（按本轮揭示表）；叙述里的价格指数、档位保持原样。
- 报告的 `evidence_bundle`、指标值是真实值；SSE `done.answer` 文本经同样的别名替换。
- **流式 token**：服务端在转发 `token` 前做增量别名替换——遇到可能是别名前缀的尾巴（`s_` 或 `s_` + 十六进制）时暂留少量字符，凑齐别名再替换，非别名文本即到即发。前端契约不变。
- **非流式 `ask()` 与历史恢复**：`AnalysisAgentService.ask()` 和 `app/api/routes/analysis_agent.py::extract_analysis_messages` 走同一水合函数，历史正文与报告一起还原。

### 4.3 历史回看

Checkpointer 里的 `ToolMessage` 是脱敏版本（不落真实值）。新表 `analysis_turn_reveals` 按 `thread_id + turn_seq` 加密保存本轮揭示表与裁剪后、脱敏前的 payload（AES-256-GCM，租户密钥派生），历史恢复时解密后走同一 `finalize_report`。历史正文只做别名替换（别名映射表持久在 `analysis_sku_aliases`）。

### 4.4 密钥与映射表

- 租户密钥：`HKDF(SECRET_KEY, salt=owner_id)` 派生两个子密钥：HMAC 用、加密用。不落库。
- 新表 `analysis_sku_aliases`：`owner_id`、`alias`、`sku_ciphertext`（AES-GCM 加密）、`sku_hmac`、`created_at`；唯一约束 `(owner_id, alias)`、`(owner_id, sku_hmac)`。首次使用时惰性写入。`SECRET_KEY` 轮换会导致旧别名映射不可解密，需重建；在文档和限制中说明。
- 新增依赖 `cryptography`（AESGCM + HKDF）。

## 5. 计算类工具的适配

- `calculate_sales_change`、`detect_sales_anomalies`、`calculate_price_gap`：指数是线性缩放，变化率、z 分数、指数差对缩放不变，算法不改；输入说明改为接受指数，输出中的绝对值转指数差值或档位后脱敏。
- **`calculate_conversion_change` 例外**：订单与访客指数基数不同，换算率会偏差，改为由服务端用原始值计算转化率变化并只返回档位；工具签名改为接收商品与时段（或由 `compare_sales_periods` 一并返回），不再要求模型传指数。
- **修复现有缓存缺陷**：`computation_tools._guard_invoke` 目前用 `{}` 作为 guard 参数，导致同一计算工具第二次调用命中缓存、返回上一次结果。改为把真实入参传给 `guard.invoke`，并在脱敏改造时补回归测试。

## 6. 新增能力（本次一起补）

### 6.1 退款率

`query_refund_rate(product_id, date_from, date_to)`，数据来自 `product_daily_metrics`：

- 退款率 = 区间 `refund_amount` 合计 / 区间 `revenue` 合计（按币种分组）；`refund_amount` 为负的调整项原值计入，不取绝对值；
- 只统计 `revenue` 与 `refund_amount` 均已知的日期，返回覆盖天数；区间内无有效日期 → `unknown`；
- 档位 `none` / `low` / `medium` / `high`（阈值可配）；趋势 `up` / `down` / `flat` / `unknown`，与紧邻的前一个等长区间比较；
- 证据指标 `refund_rate`，单位 `ratio`。

### 6.2 毛利安全垫

`query_margin_cushion(product_id)`，读标价 + 当前生效成本（`pricing.cost_service.get_effective_cost`，`as_of` 为当前时刻）+ 当前生效费用配置（`load_fee_configs`）：

- 安全垫 =（标价 − 成本 − 费用）/ 标价；档位 `negative` / `thin` / `normal` / `healthy` / `unknown`；
- 无标价、无成本、或固定费用币种与商品币种不一致 → `unknown` 并附口径限制；
- 证据指标 `margin_cushion`。

### 6.3 不做

不新增 ROI 表和工具；不新增流量结构字段。

## 7. 不改的东西

- 现有 REST API（商品、销售、库存、促销、竞品、定价预览）的请求/响应结构不变。
- 商品标题、竞品名称、仓库名称不脱敏。
- 现有 `price_index` 口径不变。
- 数据库业务表不改；只新增 `analysis_sku_aliases`、`analysis_turn_reveals` 两张表和一个迁移（接当前 head `655acfd1f343`）。

## 8. 涉及文件

| 文件 | 改动 |
|---|---|
| `backend/app/domains/analysis/masking_policy.py` | 新增：阈值、档位、指数基数 |
| `backend/app/domains/analysis/masking.py` | 新增：租户密钥派生、SKU 别名、脱敏转换器、揭示表、水合、流式别名替换 |
| `backend/app/domains/analysis/agent_tools.py` | 改：Guard 接入脱敏与揭示表；保留脱敏前完整 payload；别名参数解析；新增退款率、毛利安全垫工具 |
| `backend/app/domains/analysis/computation_tools.py` | 改：输出包统一信封；修复缓存键；转化率改为服务端计算；结果脱敏 |
| `backend/app/domains/analysis/query_service.py` | 改：新增退款率、毛利安全垫只读查询 |
| `backend/app/domains/analysis/report_evidence.py` | 改：从揭示表/脱敏前 payload 重建证据，水合指标与正文别名 |
| `backend/app/domains/analysis/evidence_schemas.py` | 改：新增 `PricingEvidenceSource`（毛利证据来源） |
| `backend/app/domains/analysis/analysis_agent_service.py` | 改：保存/加载揭示表；SSE 流式 token、done、ask 输出水合 |
| `backend/app/api/routes/analysis_agent.py` | 改：历史恢复加载揭示表并水合正文与报告 |
| `backend/app/domains/analysis/report_parsing.py` | 改：新指标别名与单位 |
| `backend/app/models.py` / 新迁移 | 新增两张表 |
| `backend/pyproject.toml` | 新增 `cryptography` |
| 测试 | 新增脱敏/水合/流式替换/退款率/毛利/缓存回归测试，更新现有断言价格指数的用例 |

## 9. 风险与限制

- 别名确定性：同一租户同一 SKU 在不同会话得到同一别名，便于模型跨轮/跨工具识别；跨租户不同（密钥含 owner_id）。
- 模型仍可从指数推断量级（1000 元 = 100 的固定基数会让模型知道"约多少千元"），但拿不到精确值；这是指数与可用性的折中。
- 模型可能从商品标题、促销名称里读到数字；不在本次范围。
- 历史会话若在本次改造前产生，没有揭示表，历史证据按现有方式降级。
- `SECRET_KEY` 轮换后别名映射不可解密。

## 10. 本轮审阅后我自定的调用（供审阅）

- 指数固定基数（1000 元 / 100 单 / 100 件 / 1000 访客 = 100），而非按商品基线，保证跨商品可比。
- 转化率变化改为服务端用原始值计算，模型只拿档位；不要求模型用指数相除。
- 修复 `computation_tools` 的 Guard 缓存键缺陷，纳入本次范围。
- 计算类工具结果统一包一层 `source`/`data` 信封，和查询工具走同一脱敏、证据、raw_data 链路。
- 流式 token 由服务端做增量别名替换（少量尾字符暂留），前端契约不变，不改为整段缓冲。
- 工具参数里的 SKU 别名由工具层解析回真实 SKU；对外 SSE 展示也水合。
- 退款率、毛利安全垫、库存健康度的具体口径按 §3、§6 定义；缺数据一律 `unknown`，不补 0。
- 竞品评分/评价数不脱敏；证据里的价格保持现有 `price_index` 口径。
