# 代码文件索引

> 定位入口，不是完整文件清单。只收录已核验且对后续开发有复用价值的文件。全量来自 2026-12-02 当前仓库检查。

## 后端

| 相对路径 | 职责 | 关联领域/能力 | 关联 EC | 最近核验 |
| --- | --- | --- | --- | --- |
| `backend/app/main.py` | FastAPI 应用、lifespan、CORS、请求日志、Langfuse/Checkpointer 生命周期 | 基础设施 | EC-003/004 | 2026-12-02 |
| `backend/app/api/main.py` | `api_router` 聚合所有路由（EC-023 注册 `competitor_imports`） | 基础设施 | EC-004/023 | 2026-12-04 |
| `backend/app/api/deps.py` | 认证依赖：`SessionDep`/`AsyncSessionDep`/`CurrentUser`/`CurrentUserAsync`/superuser；JWT+Cookie 取 token | 身份与权限 | EC-004 | 2026-12-02 |
| `backend/app/core/config.py` | Pydantic Settings（DB/LLM/Milvus/Langfuse/限流/Cookie/SHOP_TIMEZONE） | 基础设施 | EC-003/004 | 2026-12-02 |
| `backend/app/core/db.py` | 同步 `engine` + 异步 `async_engine`/`async_session_maker` | 基础设施 | EC-004 | 2026-12-02 |
| `backend/app/core/security.py` | JWT 签发/校验、口令哈希（argon2+bcrypt）、auth Cookie | 身份与权限 | EC-004 | 2026-12-02 |
| `backend/app/core/rate_limit.py` | 进程内滑动窗口限流（按 IP） | 安全 | EC-004 | 2026-12-02 |
| `backend/app/core/checkpointer.py` | LangGraph `AsyncPostgresSaver` 管理 | Agent / Checkpointer | EC-004 | 2026-12-02 |
| `backend/app/models.py` | 用户/Item/知识库/文档/chunk/会话模型与 Schema；末尾注册电商模型 import | 身份 + 知识库 + 电商注册 | EC-003/004 | 2026-12-02 |
| `backend/app/models_ecommerce.py` | 14 张电商表、10 枚举、`EcommerceBase`/`MutableEcommerceBase`、`enum_column`/`currency_column`；`promotion_products` 含 owner 复合外键与 product_id 索引；EC-023 新增 `competitor_import_batches`（导入批次元数据与计数，不存文件内容） | products/sales/competitors | EC-002/003/004/014/023 | 2026-12-04 |
| `backend/app/domains/__init__.py` | 电商领域模块包边界；新电商业务逻辑放 `app/domains/<domain>/` | 电商架构 | EC-004 | 2026-12-02 |
| `backend/app/domains/products/service.py` | 商品域 Service：CRUD、分页筛选、SKU 唯一、软删归档 | 电商 / 商品 | EC-010 | 2026-12-02 |
| `backend/app/domains/products/schemas.py` | 商品 API Schema（Create/Update/Public/列表） | 电商 / 商品 | EC-010 | 2026-12-02 |
| `backend/app/api/routes/products.py` | 商品 CRUD 路由（DELETE=归档软删） | 电商 / 商品 | EC-010 | 2026-12-02 |
| `backend/app/domains/sales/service.py` | 销售域 Service：销售口径常量、净额折算、幂等订单导入、带 owner 过滤的只读查询 | 电商 / 销售 | EC-011 | 2026-12-02 |
| `backend/app/domains/sales/schemas.py` | 订单导入输入、导入报告、订单只读输出 Schema（不含 customer_ref） | 电商 / 销售 | EC-011 | 2026-12-02 |
| `backend/app/api/routes/orders.py` | 订单只读路由（列表、详情含明细，跨租户 404） | 电商 / 销售 | EC-011 | 2026-12-02 |
| `backend/scripts/seed_orders.py` | 演示订单 seed（is_demo=True，幂等；依赖 seed_products.py） | 电商 / 销售 | EC-011 | 2026-12-02 |
| `plan/architecture/sales-metric-definitions.md` | 销售统计口径：状态计入规则、部分退款、金额币种、导入规则；EC-012 追加日指标口径 | 电商 / 销售 | EC-011/012 | 2026-12-02 |
| `backend/app/domains/sales/metrics_service.py` | 日指标 Service：业务日换算、范围校验、NULL 汇总、按币种汇总、幂等导入 | 电商 / 销售 | EC-012 | 2026-12-02 |
| `backend/app/domains/sales/metrics_schemas.py` | 日指标导入、导入报告、查询与汇总输出 Schema | 电商 / 销售 | EC-012 | 2026-12-02 |
| `backend/app/api/routes/product_metrics.py` | 日指标只读路由（列表、汇总，跨租户 404，范围非法 422） | 电商 / 销售 | EC-012 | 2026-12-02 |
| `backend/app/domains/sales/inventory_service.py` | 库存 Service：采集延迟、当前库存、历史查询、幂等导入（冲突只标记不覆盖） | 电商 / 销售 | EC-013 | 2026-12-02 |
| `backend/app/domains/sales/inventory_schemas.py` | 库存导入、导入报告、快照与当前库存输出 Schema | 电商 / 销售 | EC-013 | 2026-12-02 |
| `backend/app/api/routes/inventory.py` | 库存只读路由（当前库存、历史，跨租户 404，范围非法 422） | 电商 / 销售 | EC-013 | 2026-12-02 |
| `backend/app/domains/sales/promotion_service.py` | 促销 Service：区间重叠、状态派生、折扣异常与叠加标记、带 owner 过滤的只读查询 | 电商 / 销售 | EC-014 | 2026-12-03 |
| `backend/app/domains/sales/promotion_schemas.py` | 促销列表、详情、商品促销背景输出 Schema（只读，无写入 Schema） | 电商 / 销售 | EC-014 | 2026-12-03 |
| `backend/app/api/routes/promotions.py` | 促销只读路由（列表、详情、商品促销背景，跨租户 404，范围非法 422，无写接口） | 电商 / 销售 | EC-014 | 2026-12-03 |
| `backend/app/domains/sales/stats_schemas.py` | 销售统计 Schema：单期聚合、双期对比、变化率、口径说明 | 电商 / 销售 | EC-015 | 2026-12-03 |
| `backend/app/domains/sales/stats_service.py` | 销售统计 Service：按商品+日期区间聚合销售额/销量/订单数、双期对比及变化率、零除与区间重叠处理 | 电商 / 销售 | EC-015 | 2026-12-03 |
| `backend/app/api/routes/sales_stats.py` | 销售统计只读路由（单期聚合、双期对比，跨租户 404，区间非法 422） | 电商 / 销售 | EC-015 | 2026-12-03 |
| `backend/app/domains/sales/demo_dataset.py` | 演示数据集：确定性生成、幂等 seed、重置与环境保护（`is_demo=True`、`source_type=demo`） | 电商 / 演示数据 | EC-016 | 2026-12-03 |
| `backend/app/domains/sales/performance_schemas.py` | 销售商品表现 Schema：趋势点、排名条目、汇总摘要 | 电商 / 销售 | EC-017 | 2026-12-03 |
| `backend/app/domains/sales/performance_service.py` | 商品表现 Service：单商品按天趋势、多商品 Top/Bottom 排名（同值稳定）、全量汇总；复用 EC-015 聚合口径 | 电商 / 销售 | EC-017 | 2026-12-03 |
| `backend/app/api/routes/sales_performance.py` | 商品表现只读路由（趋势、排名、汇总，跨租户 404，区间/排序非法 422） | 电商 / 销售 | EC-017 | 2026-12-03 |
| `backend/scripts/seed_demo_dataset.py` | 演示数据集命令行入口（`--reset` 需 development 或 `--allow-reset`） | 电商 / 演示数据 | EC-016 | 2026-12-03 |
| `backend/app/domains/competitors/schemas.py` | 竞品域 Schema：竞品、竞品商品、关联的 Create/Update/Public；`product_url` 仅允许 http/https，拒绝控制字符、内嵌凭据与超长，仅存不抓取 | 电商 / 竞品 | EC-020 | 2026-12-04 |
| `backend/app/domains/competitors/service.py` | 竞品域 Service：竞品/竞品商品 CRUD 与软删（archived）、重复检测、关联新建（inactive 复活原行）与软解除，全部带 owner 过滤；EC-022 起竞品已归档时禁止新建或复活关联 | 电商 / 竞品 | EC-020/022 | 2026-12-04 |
| `backend/app/api/routes/competitors.py` | 竞品 CRUD 路由（DELETE=归档，跨租户 404，重复 409） | 电商 / 竞品 | EC-020 | 2026-12-04 |
| `backend/app/api/routes/competitor_products.py` | 竞品商品 CRUD 与关联管理路由（`/competitor-products/{id}/links`，DELETE 关联=置 inactive） | 电商 / 竞品 | EC-020 | 2026-12-04 |
| `backend/tests/ecommerce/test_competitors_api.py` | 竞品与竞品商品 API 测试：CRUD、软删、重复、跨租户、分页、URL 校验、XSS | 电商 / 竞品 | EC-020 | 2026-12-04 |
| `backend/tests/ecommerce/test_competitor_links_api.py` | 关联 API 测试：多对多、重复 409、解除后复活、归档限制、跨租户隔离 | 电商 / 竞品 | EC-020 | 2026-12-04 |
| `backend/tests/ecommerce/test_competitor_management_api.py` | 竞品管理补充测试：竞品归档后禁止新建/复活关联、竞品级归档保留快照历史与自有商品、不存在对象 404、IDOR、输入长度与空值 422、响应字段白名单与批量赋值忽略 | 电商 / 竞品 | EC-022 | 2026-12-04 |
| `backend/app/domains/competitors/snapshot_schemas.py` | 竞品价格快照 Schema：写入输入（价格须为正、币种必填、source_ref 拒绝控制字符、非 ok 不带价格、可选 collection_run_id 关联批次）、历史输出（含 `conflict` 标记）、写入结果 | 电商 / 竞品 | EC-021/026 | 2026-12-04 |
| `backend/app/domains/competitors/snapshot_service.py` | 竞品价格快照 Service：只追加幂等写入（不覆盖，差异只标记，透传 collection_run_id 至快照行）、历史查询（owner 过滤、时间范围、分页上限、乱序按 observed_at 排序）、同一时刻多来源价格不一致标记冲突；已归档竞品商品可查历史但不可写入 | 电商 / 竞品 | EC-021/026 | 2026-12-04 |
| `backend/app/api/routes/competitor_snapshots.py` | 竞品价格历史只读路由（`GET /competitor-products/{id}/snapshots`，跨租户 404，范围非法 422，无写接口） | 电商 / 竞品 | EC-021 | 2026-12-04 |
| `backend/tests/ecommerce/test_competitor_snapshots_service.py` | 快照 Service 测试：金额精度、空值、非法输入、幂等不覆盖、来源冲突、乱序、未来时间、范围、跨租户、归档 | 电商 / 竞品 | EC-021 | 2026-12-04 |
| `backend/tests/ecommerce/test_competitor_snapshots_api.py` | 快照历史 API 测试：来源与时间可追溯、状态筛选、冲突标记、跨租户 404、范围 422、分页、无写接口 | 电商 / 竞品 | EC-021 | 2026-12-04 |
| `backend/app/domains/competitors/import_schemas.py` | CSV 导入 Schema 与限额常量（2 MB / 1000 行 / 12 列 / 回显 64 字符）、行结果、导入报告、批次输出；模板列顺序 | 电商 / 竞品 | EC-023 | 2026-12-04 |
| `backend/app/domains/competitors/import_service.py` | CSV 导入 Service：内存解析不落盘、UTF-8/BOM 与二进制伪装校验、公式前缀拒绝（含未 strip 原始值检查）、回显截断转义、按 external_id 匹配竞品商品、预览不写库、部分成功、逐行走 `record_snapshot`、批次记录与查询、模板生成 | 电商 / 竞品 | EC-023 | 2026-12-04 |
| `backend/app/api/routes/competitor_imports.py` | 竞品 CSV 导入路由（`/competitor-imports`：模板下载、preview、导入、批次列表；扩展名/MIME/大小边界，跨租户 404，归档 409） | 电商 / 竞品 | EC-023 | 2026-12-04 |
| `backend/tests/ecommerce/test_competitor_import_service.py` | CSV 导入 Service 测试：恶意文件、编码、列与行上限、公式注入、默认 source_ref、部分成功、重复导入幂等与 differs、跨租户、归档、错误回显不含其他单元格 | 电商 / 竞品 | EC-023 | 2026-12-04 |
| `backend/tests/ecommerce/test_competitor_import_api.py` | CSV 导入 API 测试：模板鉴权、预览→导入流程、上传边界（400/413/415）、422、跨租户 404、归档 409、未认证、批次分页与租户隔离 | 电商 / 竞品 | EC-023 | 2026-12-04 |
| `backend/app/domains/competitors/collection_run_schemas.py` | 采集批次只读输出 Schema：`CollectionRunPublic`（id/owner_id/status/started_at/finished_at/item_total/item_ok/item_failed/error_summary） | 电商 / 竞品 | EC-026 | 2026-12-04 |
| `backend/app/domains/competitors/collection_run_service.py` | 采集批次 Service：`create_run`（建立并立即置 running）、`finish_run`（派生 succeeded/partial/failed）、`abort_run`（进程中断/超时恢复）、`get_run`/`list_runs`（带 owner 过滤）；error_summary 截断 1000 字符 | 电商 / 竞品 | EC-026 | 2026-12-04 |
| `backend/tests/ecommerce/test_collection_run_service.py` | 采集批次 Service 测试（20 个用例）：生命周期、状态派生、error_summary 截断、崩溃恢复、CHECK 违反回滚、跨租户隔离、collection_run_id 关联快照、重复触发幂等去重、分页 | 电商 / 竞品 | EC-026 | 2026-12-04 |
| `backend/app/domains/competitors/provider_schemas.py` | 竞品数据源 Provider 协议 DTO 与错误类型：`ProviderRequest`（不接受 URL，`external_id` 白名单且拒绝 IP 字面量）、`ProviderObservation`（标准化价格/币种/时间/状态/来源，非 ok 不带价、ok 必须有价、划线价不低于现价）、`ProviderError` 及 6 个子类（timeout/rate_limited/schema_changed/unsupported/blocked/unavailable） | 电商 / 竞品 | EC-024 | 2026-12-04 |
| `backend/app/domains/competitors/provider.py` | Provider 协议 `CompetitorPriceProvider`、每来源 `ProviderConfig`（超时/重试次数/独立限流与排队预算/allowlist/响应上限）、`ProviderRegistry`（未注册即拒绝）、`fetch_observation`（按配置推导安全截止时间，排队预算独立于网络超时）、`to_snapshot_write`（`source_type=provider`，错误详情不入快照）；无 DB 访问 | 电商 / 竞品 | EC-024 | 2026-12-04 |
| `backend/app/domains/competitors/provider_http.py` | 受控 HTTP Provider 基类：仅 https、域名 allowlist、拒绝 IP 字面量与单标签/内网后缀、userinfo 与非常规端口、DNS 解析须全部公网、禁止重定向、TLS 强制、`trust_env=False`、响应体上限、429 解析 Retry-After、复用 `retry_service.retry_async`、每来源独立滑动窗口限流、API Key 入请求头但不入错误信息 | 电商 / 竞品 | EC-024 | 2026-12-04 |
| `backend/tests/ecommerce/test_competitor_provider.py` | Provider 测试（91 个用例）：输入/输出契约、快照映射、注册表、硬超时、SSRF 与恶意 URL（http/私网/元数据地址/内网后缀/端口/重定向）、429/5xx/4xx/超时重试、结构变化、空结果、字段缺失、独立限流、密钥不外泄、无 DB 依赖与不反向依赖 API 层的静态检查 | 电商 / 竞品 | EC-024 | 2026-12-04 |
| `backend/app/domains/competitors/csv_provider.py` | CSV Provider Adapter：`CsvSourceManifest`（来源标识/授权说明/采集时间/字段映射）、`CsvProvider`（内存索引单条查询，未命中 missing）、`load_csv_provider` 工厂（复用 EC-023 解析链，duplicate external_id 拒绝整批）；无 DB、无网络 | 电商 / 竞品 | EC-025 | 2026-12-04 |
| `backend/tests/ecommerce/test_competitor_csv_provider.py` | CSV Provider 测试（36 个用例）：Manifest 字段、构建与字段映射、fetch 命中/未命中、各类格式错误、Registry 集成、to_snapshot_write 映射、静态依赖检查 | 电商 / 竞品 | EC-025 | 2026-12-04 |
| `backend/app/domains/competitors/analysis_schemas.py` | 竞品价格分析 Schema：`SnapshotPoint`（快照 ID/价格/币种/观测与采集时间/来源/冲突/龄期）、`PriceChange`（绝对变化、百分比、采集间隔、新鲜度阈值的 status+reason）、`PriceGapItem`/`ProductPriceGap`（自有标价与竞品最新价差） | 电商 / 竞品 | EC-027 | 2026-12-04 |
| `backend/app/domains/competitors/analysis_service.py` | 竞品价格分析 Service（只读、无网络、无写库）：`compute_price_change` 默认取最近两条 ok 且非空价快照（可显式指定基期/现期），`compute_price_gap` 用 `products.list_price` 对比 active 关联竞品最新 ok 快照；金额 ROUND_HALF_UP 到分、比率到 0.0001，除零/币种不同/同刻来源冲突/过期均显式 not_computable，对比上限 20 | 电商 / 竞品 | EC-027 | 2026-12-04 |
| `backend/app/api/routes/competitor_analysis.py` | 竞品价格分析只读路由：`GET /competitor-products/{id}/price-change`、`GET /products/{id}/price-gap`；跨租户与不存在对象 404、参数非法与超限 422，无法计算仍返回 200+status/reason/limitations | 电商 / 竞品 | EC-027 | 2026-12-04 |
| `backend/tests/ecommerce/test_competitor_analysis_service.py` | 分析 Service 测试（24 个用例）：Decimal 精度、零基期、币种不一致、同刻多来源、来源冲突、空值与非 ok 快照、乱序、新鲜度与采集滞后、显式快照校验、跨租户、归档、关联状态、对比上限 | 电商 / 竞品 | EC-027 | 2026-12-04 |
| `backend/tests/ecommerce/test_competitor_analysis_api.py` | 分析 API 测试（8 个用例）：证据可追溯（来源/观测与采集时间/限制说明）、显式快照参数 422/404、跨租户 404、价差输出、对比上限 422、只读与未认证 | 电商 / 竞品 | EC-027 | 2026-12-04 |
| `backend/app/domains/analysis/evidence_schemas.py` | 经营分析证据与结论引用契约，复用 RAG 文档与分块 ID、竞品快照 ID，校验证据可用性和比较口径 | 电商 / 经营分析 | EC-030 | 2026-12-07 |
| `backend/tests/ecommerce/test_evidence_schemas.py` | 证据契约测试，覆盖 JSON 序列化、来源缺失、结论引用与多来源冲突 | 电商 / 经营分析 | EC-030 | 2026-12-07 |
| `backend/app/domains/analysis/query_schemas.py` | 只读查询门面契约：`QueryContext`（仅服务端可信 owner_id）、`PageParams`（默认 20/上限 100）、`QueryPeriod`（day/instant）、`QueryPage`/`QueryValue` 结果信封、`QueryError`/`QueryErrorCode`、时间范围校验（上限 366 天） | 电商 / 经营分析 | EC-031 | 2026-12-07 |
| `backend/app/domains/analysis/query_service.py` | 只读查询门面（15 个函数）：商品、销售聚合/汇总/趋势/排名、日指标与流量、库存、促销、竞品与快照、竞品价格变化/价差；统一分页与时间范围、异常映射为 `QueryError`、无裸 SQL、全部委托既有域 Service 并携带 owner 过滤 | 电商 / 经营分析 | EC-031 | 2026-12-07 |
| `backend/tests/ecommerce/test_query_service.py` | 门面测试（35 个用例）：上下文不可变、分页与时间范围边界、跨租户隔离与 404、空结果与缺失字段标注、上游异常映射、源码无裸 SQL 静态检查 | 电商 / 经营分析 | EC-031 | 2026-12-07 |
| `backend/app/domains/analysis/computation_schemas.py` | 确定性计算契约：`SalesPeriodInput`（商品/店铺级、缺失值、演示标识）、`ChangeMetric`/`SalesChange`、`ConversionChange`、`PricePoint`/`PriceGapResult`、`AnomalyThresholds`/`AnomalyReport`、`ComputationError` | 电商 / 经营分析 | EC-033 | 2026-12-07 |
| `backend/app/domains/analysis/computation_service.py` | 纯 Python 确定性计算（不读库、不联网）：销量变化、转化变化、价差、修正 z 分数异常检测、证据包组装；缺失不补 0、零基期不出无穷、阈值与覆盖率随结果回传 | 电商 / 经营分析 | EC-033 | 2026-12-07 |
| `backend/tests/ecommerce/test_computation_service.py` | 确定性计算测试（34 个用例）：正常/零基期/缺失/币种不一致/小样本、表驱动与人工计算对照、价差边界与上限、异常断档/方向/重复日期/混合币种、证据包可追溯与序列化 | 电商 / 经营分析 | EC-033 | 2026-12-07 |
| `backend/app/domains/analysis/knowledge_service.py` | 知识库检索门面：归属解析、分类过滤、注入包裹、空/失败三种语义分流、`retrieve_chunks_sync` 同步检索 | 电商 / 经营分析 | EC-034 | 2026-12-07 |
| `backend/app/domains/analysis/knowledge_tools.py` | `search_business_knowledge` 知识库检索 LangChain Tool；复用 ToolCallGuard；白名单 `KNOWLEDGE_TOOL_NAMES` | 电商 / 经营分析 | EC-034 | 2026-12-07 |
| `backend/tests/ecommerce/test_knowledge_tools.py` | 知识库工具测试（16 个用例）：分类约束、跨租户、引用定位、过期标记、注入包裹、空/失败语义 | 电商 / 经营分析 | EC-034 | 2026-12-07 |
| `backend/app/models.py` | 末尾新增 `AnalysisConversation`（EC-035）：经营分析会话表，无 KB 外键；`AnalysisAgentRequest`/`AnalysisAgentAskResponse`/`AnalysisConversationPublic` Schema；EC-041 为 `UserBase`/`UserUpdate` 增加 `is_approver`（仅供超管授予） | 电商 / 经营分析 / 身份 | EC-035/041 | 2026-12-09 |
| `backend/app/alembic/versions/a1c7e3f9d5b2_add_analysis_conversation.py` | 新建 `analysis_conversation` 表，含 owner CASCADE 外键与索引，可逆（当前 head） | 电商数据 | EC-035 | 2026-12-07 |
| `backend/app/services/conversation_service.py` | EC-035 新增 `build_analysis_thread_id`（`user:{uid}:analysis:{cid}`，与知识库 Agent `kb:` 命名空间隔离） | Agent / Checkpointer | EC-035 | 2026-12-07 |
| `backend/app/domains/analysis/computation_tools.py` | EC-033 四个确定性计算函数的 LangChain 工具包装（无 DB）：`calculate_sales_change`、`calculate_conversion_change`、`calculate_price_gap`、`detect_sales_anomalies`；`COMPUTATION_TOOL_NAMES` 白名单 | 电商 / 经营分析 | EC-035 | 2026-12-07 |
| `backend/app/domains/analysis/analysis_agent_service.py` | 经营分析 Agent Service：同步 Session + 单 run 共享 ToolCallGuard、13 工具（查询+计算+知识库）、recursion_limit=25、SSE 推送 ToolCallRecord、取消处理、Langfuse 追踪；`ALL_ANALYSIS_TOOL_NAMES` 合并白名单；EC-036 增加系统提示输出格式段、`_try_parse_report`（围栏剥离 + 花括号平衡扫描 + 末尾优先候选）、`report` SSE 事件与 `done.structured`；EC-053 采用最终图消息并从本轮 ToolMessage 构造可核验证据 | 电商 / 经营分析 | EC-035, EC-036, EC-053 | 2026-12-10 |
| `backend/app/api/routes/analysis_agent.py` | 经营分析 Agent 路由：`POST /agent/analysis`（非流式）、`POST /agent/analysis/stream`（SSE）、会话创建/列表；EC-036 增加 `DELETE /agent/analysis/conversations/{id}`（204，ownership）与 `GET .../{id}/messages`（按同一 thread_id 读 Checkpointer，`extract_analysis_messages` 跳过 tool_calls 中间消息）；owner_id 只来自认证上下文，同步 Session 按请求创建；EC-053 历史按用户消息划分轮次并复用服务端证据提取 | 电商 / 经营分析 | EC-035, EC-036, EC-053 | 2026-12-10 |
| `backend/tests/ecommerce/test_analysis_agent_service.py` | 经营分析 Agent 专项测试（26 个用例）：白名单、guard 共享、计算工具正常/异常、越权、thread_id 格式与隔离、AnalysisConversation 字段、SSE 事件序列（打桩模型）、取消传播、静态只读性 | 电商 / 经营分析 | EC-035 | 2026-12-07 |
| `backend/app/domains/analysis/report_schemas.py` | 分析报告契约：`AnalysisReport`（query/status/conclusion/metrics/sections/evidence_bundle）、`ReportMetric`、`ReportSection`、`ReportStatus`；复用 EC-030 `EvidenceBundle`；校验指标名唯一、非 complete 必须有 limitation、inference 必须带 evidence_ids、证据引用存在且非 unavailable、序列化上限 100 KB | 电商 / 经营分析 | EC-036 | 2026-12-08 |
| `backend/app/domains/analysis/report_evidence.py` | 从当前轮经授权的销售与竞品查询 ToolMessage 提取 EvidenceBundle，匹配可信指标值，流式报告与历史共用 | 电商 / 经营分析 | EC-053 | 2026-12-10 |
| `backend/tests/ecommerce/test_report_schemas.py` | 报告 DTO 契约测试（25 个用例）：必填与长度、指标单位/币种组合、重复指标、§状态与 limitation、inference 证据引用、evidence_id 存在性与 unavailable、大小上限、不可变性 | 电商 / 经营分析 | EC-036 | 2026-12-08 |
| `backend/tests/ecommerce/test_sse_events.py` | SSE 报告事件测试（13 个用例）：report 在 done 前发出、解析失败降级 structured=false、旧事件载荷兼容、超大报告降级、解析鲁棒性（围栏/前后缀叙述/非报告 JSON/字符串内花括号）、系统提示无转义花括号 | 电商 / 经营分析 | EC-036 | 2026-12-08 |
| `backend/tests/ecommerce/test_analysis_conversations_api.py` | 会话 API 测试（10 个用例）：删除 204/列表移除/跨租户 404/不存在 404、读历史空结果/跨租户 404/不存在 404、`extract_analysis_messages` 保留 human 与最终 AI、跳过 tool_calls、纯文本无 report | 电商 / 经营分析 | EC-036 | 2026-12-08 |
| `backend/tests/ecommerce/test_agent_tools.py` | 工具调用守卫测试（25 个用例）：调用上限、去重、参数校验、只读、时间预算仅累计工具执行时长、模型空闲不消耗预算 | 电商 / 经营分析 | EC-032, EC-036 | 2026-12-08 |
| `frontend/src/routes/_layout/analysis.tsx` | 经营分析对话页复用会话 SDK 和 SSE fetch；按完成、停止、失败和断连显示状态，原会话重试，历史请求隔离及刷新恢复 | 前端 / 经营分析 | EC-036, EC-053 | 2026-12-10 |
| `frontend/src/components/Analysis/stream.ts` | SSE 分帧、单事件大小限制及事件 ID 去重；完成由终止帧确认，支持 AbortSignal | 前端 / 经营分析 | EC-053 | 2026-12-10 |
| `frontend/src/components/Analysis/ReportCard.tsx` | 报告解码与纯文本渲染，按结论、推断、建议和限制展示，支持展开销售订单聚合和竞品快照证据 | 前端 / 经营分析 | EC-053 | 2026-12-10 |
| `backend/tests/ecommerce/test_demo_dataset.py` | 演示数据集测试：确定性、关系完整、指标与订单一致、幂等、reset 隔离、demo 标识 | 电商 / 演示数据 | EC-016 | 2026-12-03 |
| `backend/app/crud.py` | 同步 CRUD：user/item/kb/document/chunk/conversation，知识库分类条件同时应用于列表和总数 | 知识库 | EC-004, EC-055 | 2026-12-11 |
| `backend/app/crud_async.py` | 异步 CRUD：KB/会话归属查询、`touch_conversation` | 知识库 / Agent | EC-004 | 2026-12-02 |
| `backend/app/services/agent_service.py` | LangGraph ReAct Agent、`search_knowledge_base` Tool、SSE 事件流、历史截断、Langfuse 配置 | Agent / RAG | EC-004 | 2026-12-02 |
| `backend/app/services/retrieval_service.py` | 三阶段检索 + 错误分类 + 重试；**不校验 owner** | RAG | EC-004 | 2026-12-02 |
| `backend/app/services/vector_store_service.py` | Milvus 客户端：collection 管理、insert/delete/search（按 KB 过滤） | RAG | EC-004 | 2026-12-02 |
| `backend/app/services/embedding_service.py` | Embedding 封装 | RAG | EC-004 | 2026-12-02 |
| `backend/app/services/retry_service.py` | 通用重试（异步/同步，DB 错误分类） | RAG / 基础设施 | EC-004 | 2026-12-02 |
| `backend/app/services/conversation_service.py` | `build_conversation_thread_id`（用户/KB/会话 → thread_id） | Agent / Checkpointer | EC-004 | 2026-12-02 |
| `backend/app/services/document_service.py` | 上传校验/落盘/删除（路径逃逸防护） | 知识库 | EC-004 | 2026-12-02 |
| `backend/app/services/document_processing.py` | 文档处理编排 | 知识库 | EC-004 | 2026-12-02 |
| `backend/app/api/routes/knowledge_base_agent.py` | Agent 非流式 + SSE 流式端点；KB/会话归属校验；限流 | Agent / SSE | EC-004 | 2026-12-02 |
| `backend/app/api/routes/knowledge_bases.py` | 知识库 CRUD，分类筛选、分页上限及认证账号归属 | 知识库 | EC-004, EC-055 | 2026-12-11 |
| `frontend/src/routes/_layout/knowledge-bases.tsx` | 经营分类编辑、服务端分页筛选、旧请求取消与账号状态隔离 | 前端 / 知识库 | EC-055 | 2026-12-11 |
| `frontend/src/routes/_layout/monitoring-tasks.tsx`、`frontend/src/components/Monitoring/MonitoringTasks.tsx` | 任务分页、启停确认及运行记录，轮询并读取服务端状态 | 前端 / 监控 | EC-055 | 2026-12-11 |
| `frontend/src/routes/_layout/alerts.tsx`、`frontend/src/components/Monitoring/Alerts.tsx` | 告警列表、证据详情、确认与解决、服务端状态刷新 | 前端 / 告警 | EC-055 | 2026-12-11 |
| `backend/app/api/routes/conversations.py` | 会话 CRUD；Router 内直接查 KB 归属（耦合点） | 知识库 / Agent | EC-004 | 2026-12-02 |
| `backend/app/api/routes/documents.py` | 文档上传/列表/删除/切片查询 | 知识库 | EC-004 | 2026-12-02 |
| `backend/app/api/routes/users.py` | 用户注册/资料/改密/删除（token_version 自增） | 身份与权限 | EC-004 | 2026-12-02 |
| `backend/app/api/routes/login.py` | 登录/找回/重置 | 身份与权限 | EC-004 | 2026-12-02 |
| `backend/app/alembic/versions/e87e0cb945d5_add_ecommerce_tables.py` | 电商建表迁移 | 电商数据 | EC-003/004 | 2026-12-02 |
| `backend/app/alembic/versions/a7c3d9e1f2b4_promotion_products_owner_consistency.py` | 促销关联 owner 复合外键与 product_id 索引迁移 | 电商数据 | EC-014 | 2026-12-03 |
| `backend/app/alembic/versions/c5d8e2f1a9b3_competitor_status_and_owner_consistency.py` | 竞品三表 status、关联 created_at/updated_at、竞品名称唯一、owner 复合外键、关联 product_id 索引迁移 | 电商数据 | EC-020 | 2026-12-04 |
| `backend/app/alembic/versions/d9a4b7c3e1f6_competitor_snapshots_source_updated_and_owner_fk.py` | competitor_snapshots 新增可空 `source_updated_at`、`(competitor_product_id, owner_id)` owner 复合外键迁移 | 电商数据 | EC-021 | 2026-12-04 |
| `backend/app/alembic/versions/f3b8c1d5a7e2_competitor_import_batches.py` | 新建 `competitor_import_batches` 表（导入批次元数据、计数 CHECK、owner 复合外键、owner+created_at 索引），含完整 downgrade | 电商数据 | EC-023 | 2026-12-04 |
| `backend/app/alembic/versions/a1c7e3f9d5b2_add_analysis_conversation.py` | 新建经营分析会话表迁移 | 电商数据 / Agent | EC-035 | 2026-12-08 |
| `backend/app/alembic/versions/c8e5f2a9b4d1_add_pricing_fee_configs.py` | 新建 `pricing_fee_configs` 表（费率/固定费用、租户隔离、商品/平台级别、生效区间、CHECK 约束），含完整 downgrade（当前 head） | 定价 | EC-040 | 2026-12-08 |
| `backend/tests/ecommerce/test_constraints.py` | 29 个数据库约束测试（直连 DB，含 EC-014 促销关联 owner、索引、级联测试，EC-020 竞品名称唯一、状态 CHECK、复合外键 owner、索引、级联测试，以及 EC-021 快照 owner 复合外键、source_updated_at 可空、多来源并存、级联测试） | 电商数据 | EC-003/004/014/020/021 | 2026-12-04 |
| `backend/tests/ecommerce/test_owner_isolation.py` | owner 隔离验证：反面证明无过滤时跨用户可见；正面证明过滤后隔离正确 | 电商数据 / 权限 | EC-004 | 2026-12-02 |
| `backend/tests/ecommerce/test_dependency_direction.py` | 静态依赖检查：services 不 import app.api、crud.py 无电商模型、domains 包存在 | 架构约束 | EC-004 | 2026-12-02 |
| `backend/tests/ecommerce/test_session_boundary.py` | 同步/异步会话边界：短生命周期同步 Session + `asyncio.to_thread` 机制验证 | 架构约束 | EC-004 | 2026-12-02 |
| `backend/tests/conftest.py` | 测试夹具：DB 初始化、超管密码同步、按 ID 清理、Cookie 重置 | 测试基础设施 | EC-004 | 2026-12-02 |
| `backend/app/domains/pricing/schemas.py` | 定价情景计算契约：FeeInput、CompetitorGapRef、PricingInput/Scenario/Result、候选价 ≤10 上限。EC-054 增加试算请求与响应契约，支持 0% 和 100% 毛利底线 | 定价 | EC-040, EC-054 | 2026-12-11 |
| `backend/app/domains/pricing/pricing_service.py` | 纯 Python 定价情景计算：毛利/毛利率、最低毛利规则、费用叠加、not_computable 语义 | 定价 | EC-040 | 2026-12-08 |
| `backend/app/domains/pricing/cost_service.py` | product_costs 生效版本读取 + pricing_fee_configs 费用加载（owner 隔离） | 定价 | EC-040 | 2026-12-08 |
| `backend/app/api/routes/pricing.py` | 商品定价试算入口，认证身份提供商品归属，返回生效成本和费用口径下的候选价结果 | 定价 | EC-054 | 2026-12-11 |
| `backend/app/domains/pricing/preview_service.py` | 读取当前账号商品、生效成本和费用配置，复用定价计算服务并附数据时间 | 定价 | EC-054 | 2026-12-11 |
| `frontend/src/routes/_layout/pricing.tsx` | 候选售价、毛利与底线比较，展示口径、风险和数据时间 | 前端 / 定价 | EC-054 | 2026-12-11 |
| `frontend/src/routes/_layout/approvals.tsx`、`frontend/src/components/Approvals/` | 审批列表、变更详情、人工决定、执行与审计，操作后重新读取服务端状态 | 前端 / 审批 | EC-054 | 2026-12-11 |
| `backend/tests/ecommerce/test_pricing_service.py` | 21 项：Decimal 精度、边界值、人工复算、候选价上限 | 定价 | EC-040 | 2026-12-08 |
| `backend/tests/ecommerce/test_pricing_cost_service.py` | 11 项：成本版本选择、费用加载、租户隔离 | 定价 | EC-040 | 2026-12-08 |
| `backend/app/models_approval.py` | 审批域模型：`ApprovalStatus`/`ApprovalActionType`/`ApprovalTargetType`/`ApprovalActionKind` 枚举；`ApprovalRequest`（payload JSONB + payload_hash + 乐观锁 version）、`ApprovalAction`（只追加审计，单调 `seq`，owner 复合外键） | 审批 | EC-041 | 2026-12-09 |
| `backend/app/domains/approvals/schemas.py` | 审批契约：`ApprovalPayload`（before/after，禁 float、深度≤4、≤16KiB）、`ApprovalRequestCreate`（动作/目标配对校验）、响应体与 `MAX_PAGE_LIMIT`。EC-054 审批 payload 支持可选的 UTC 数据时间、影响及风险 | 审批 | EC-041, EC-054 | 2026-12-11 |
| `backend/app/domains/approvals/service.py` | 审批状态机 Service：canonical JSON + SHA-256、乐观锁转移、惰性过期、自批开关、审计写入与可见性规则；不执行外部写。EC-054 详情按当前账号和服务端时钟计算操作权限与到期提示 | 审批 | EC-041, EC-054 | 2026-12-11 |
| `backend/app/api/routes/approvals.py` | `/approvals/requests` 创建/列表/详情、`/approve`、`/reject`、`/actions`；404/403/409/422 语义映射，审计链只读，写操作校验 Origin（Cookie 会话防 CSRF）。EC-054 详情返回服务端操作权限与到期提示 | 审批 | EC-041, EC-054 | 2026-12-11 |
| `backend/app/alembic/versions/d1f4c7a9e2b6_add_approval_tables.py` | 新建 `approval_requests`、`approval_actions`（Identity seq、CHECK、owner 复合外键）与 `user.is_approver`，含完整 downgrade（当前 head） | 审批 | EC-041 | 2026-12-09 |
| `backend/tests/ecommerce/test_approval_service.py` | 34 项：状态机合法/非法转换、过期、自批开关、hash 篡改、乐观锁并发、越权与可见性、执行前后状态 | 审批 | EC-041 | 2026-12-09 |
| `backend/tests/ecommerce/test_approval_api.py` | 18 项：认证、创建、批准/拒绝、403 自批与他批、404 越权、409 重复、422 校验、审计链只读、`is_approver` 授权路径、Cookie 会话 Origin 校验 | 审批 | EC-041 | 2026-12-09 |
| `backend/app/domains/approvals/execution_schemas.py` | 执行契约：`ExecutionRequest`/`ExecutionResult`（succeeded/failed/unknown）、字段白名单（`price_adjust`→`price`、`promotion_publish`→`status`）、幂等键上限 128 | 审批 | EC-042 | 2026-12-09 |
| `backend/app/domains/approvals/execution_adapters.py` | `ExecutionAdapter` Protocol + 注册表 + `DemoExecutionAdapter`（不触外部平台，只回显期望变更）；真实适配器需显式注册并单独验收 | 审批 | EC-042 | 2026-12-09 |
| `backend/app/domains/approvals/execution_service.py` | 受控执行：复检（过期/hash/白名单/目标漂移）→ 幂等查重 → 乐观锁占状态 → 硬超时调 Adapter → 落执行记录与审计；`unknown` 不重试 | 审批 | EC-042 | 2026-12-09 |
| `backend/app/alembic/versions/e2a5d8b1c3f7_add_action_executions.py` | 新建 `action_executions`：`(owner_id, idempotency_key)` 唯一、owner 复合外键、4 个 CHECK、执行状态与起止时间约束（当前 head） | 审批 | EC-042 | 2026-12-09 |
| `backend/tests/ecommerce/test_execution_service.py` | 19 项：未批准/拒绝/过期不可执行、hash 篡改、价格漂移、字段白名单、幂等、Adapter 失败与超时、审计链、可见性 | 审批 | EC-042 | 2026-12-09 |
| `backend/tests/ecommerce/test_execution_api.py` | 12 项：认证、请求人/审批人执行、404 越权、重复执行幂等、409 状态冲突与漂移、422 Adapter 与幂等键校验、CSRF、执行限流 429 | 审批 | EC-042 | 2026-12-09 |
| `backend/scripts/test.sh` | 测试入口 | 测试 | EC-004 | 2026-12-02 |

## 前端

| 相对路径 | 职责 | 关联领域/能力 | 关联 EC | 最近核验 |
| --- | --- | --- | --- | --- |
| `frontend/openapi-ts.config.ts` | OpenAPI SDK 生成配置（byTags、static） | 前端基础设施 | EC-004 | 2026-12-02 |
| `frontend/src/client/` | 生成物：`sdk.gen.ts`/`types.gen.ts`/`core/serverSentEvents.gen.ts`，**禁止手改** | 前端基础设施 | EC-004 | 2026-12-02 |
| `frontend/src/routes/_layout/knowledge-bases.$knowledgeBaseId.agent.tsx` | Agent 对话页，消费 SSE | Agent / SSE | EC-004 | 2026-12-02 |
| `frontend/src/routes/_layout/workflows.tsx` | React Flow 画布演示，**无后端** | 前端遗留 | EC-004 | 2026-12-02 |
| `frontend/src/components/Workflow/` | 画布节点/配置面板组件 | 前端遗留 | EC-004 | 2026-12-02 |

## 更新规则

- 新增、删除、移动或职责变化时更新对应条目。
- 只记录仓库相对路径；不记录个人机器绝对路径。
- 路径必须来自当前仓库检查，不得从计划示例推测。
