# EC-030 最新阶段交接

- EC / 阶段 / 状态：EC-030 已验收归档。
- 日期：2026-12-07
- Git：`master`，实现已在提交 `1d39d83` 中，归档文档尚未提交。

## 当前目标与完成情况

已实现 Pydantic 证据契约和结论引用校验。文档中的 JSON 示例可逐条追溯引用，并显式标记缺失的销售证据。

## 本阶段变化

- 新增 `backend/app/domains/analysis/__init__.py`、`backend/app/domains/analysis/evidence_schemas.py`、`backend/tests/ecommerce/test_evidence_schemas.py` 和本交接。
- 更新 `plan/04-第4周-经营分析Agent/EC-030-统一经营分析证据结构.md` 的数据与接口说明及示例。
- RAG 引用沿用 `document_id` 和 `chunk_id`，竞品引用使用快照 ID，销售引用使用商品、时段和口径。涉及对象权限的读取继续由现有服务承接。
- 补充证据模型的中文注释，说明字段口径、RAG 来源投影与跨来源冲突校验。

## 验证

- 补充注释后重跑新增测试，`34 passed in 0.15s`。`ruff check`、`ruff format --check` 和 `git diff --check` 均通过。
- 在 `backend/` 运行 `../.venv/bin/python -m pytest --noconftest tests/ecommerce/test_evidence_schemas.py -q`，结果为 `34 passed in 0.11s`。
- 在 `backend/` 用 `../.venv/bin/python` 调用 `pytest.main`，参数为 `--noconftest -q` 及以下六个 `tests/ecommerce/` 下的文件。使用进程内测试配置，关闭 dotenv 加载。结果为 `203 passed in 6.32s`。
  - `test_evidence_schemas.py`
  - `test_sales_metric_rules.py`、`test_sales_stats_rules.py`
  - `test_competitor_provider.py`、`test_competitor_csv_provider.py`
  - `test_dependency_direction.py`
- 用 `EvidenceBundle.model_validate_json` 验证 EC 示例，并通过 JSON 往返、引用解析、缺失值及 JSON Schema 检查。
- 在 `backend/` 运行 `../.venv/bin/ruff check app/domains/analysis tests/ecommerce/test_evidence_schemas.py`、`../.venv/bin/ruff format --check app/domains/analysis tests/ecommerce/test_evidence_schemas.py` 和 `git diff --check`，均通过。
- 本阶段验证范围为 DTO 和无数据库回归。数据库与 API 集成用例依赖会写入测试库的全局 fixture。本次无数据库迁移及 OpenAPI SDK 变更。

## 未解决问题与风险

- 销售聚合结果只报告一个币种，消费方生成金额证据前须确认输入口径与币种一致。覆盖率未知时保留空值。
- 实际报告生成、请求中的授权数据注入和 SSE 接入由后续 EC 承接。

## 下一步

后续按第 4 周计划进入 EC-031。[EC-030 完成总结](../../completed/04-第4周-经营分析Agent/EC-030-完成总结.md)记录本次验收。
