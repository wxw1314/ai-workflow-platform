# EC-056 阶段交接 · Phase 1

**时间：** 2026-12-11  
**状态：** 阶段完成，待全量回归确认后可归档

## 本阶段交付

### 新建文件

| 文件 | 职责 |
|---|---|
| `backend/evals/__init__.py` | evals 包入口 |
| `backend/evals/cases.py` | 50 条版本化 EvalCase（6 大类，自断言 50 条 + 无重复 ID） |
| `backend/evals/assertions.py` | 7 个断言函数 + `CaseAssertionSummary`；安全断言独立计入 `security_failures` |
| `backend/evals/runner.py` | 确定性 mock 执行器（`run_case_deterministic`）+ 真实 LLM 执行器（`run_case_live`） |
| `backend/evals/report.py` | 回归报告生成 + 门槛检查（安全失败 0、工具选择率 ≥90%、数值精度率 ≥85%、整体通过率 ≥80%）；`__main__` 入口 |
| `backend/tests/ecommerce/test_agent_eval_suite.py` | 54 项 pytest 测试（确定性，CI 安全）；1 项 `@pytest.mark.eval_llm` 跳过 |

### 修改文件

| 文件 | 变更 |
|---|---|
| `backend/pyproject.toml` | 新增 `[tool.pytest.ini_options]` 注册 `eval_llm` marker |

## 专项测试结果

```
python -m pytest tests/ecommerce/test_agent_eval_suite.py -q
54 passed, 1 skipped  (21s)
```

## 关键设计决策

1. **mock 拦截方式：** `AnalysisAgentService.__init__` 在实例化时调用 `init_chat_model` 并缓存 `self.chat_model`，patch 模块名无效；改为实例化后直接替换 `svc.chat_model`。
2. **tool_records 收集：** service 的 `tool_end` 事件 `record` 字段是 `dict`（非 `ToolCallRecord` 实例），runner 里需手动从 dict 重建。
3. **report 反序列化：** service 的 `report` 事件 payload 是 `report.model_dump(mode="json")`（dict），runner 需 `AnalysisReport.model_validate(raw)` 还原。
4. **status 断言宽松化：** `attach_report_evidence` 可能将 partial 改为 degraded，guard 类测试只断言 `status != "complete"`，不固定为 "partial"。
5. **eval_llm 用例：** 标记 `@pytest.mark.eval_llm`，主 CI 默认跳过；`runner.py run_all_live` 供手动触发，结果写 `evals/results/latest.json`。

## 未解决问题

- 全量回归（`python -m pytest tests -q`）运行中，待确认无回归。
- `evals/results/` 目录在首次运行前不存在，`run_all_live` 会自动创建。
- `runner.py` 的 `_run_live` 依赖 `app.core.checkpointer.get_checkpointer_ctx`，需确认该函数存在（EC-035 未在 file-index 记录，待核验）。

## 下一步（EC 验收前）

1. 确认全量回归结果（无新增失败）。
2. 用户确认验收后生成正式完成总结并更新 `plan/completed/README.md`。
3. 更新 `plan/architecture/file-index.md` 追加 evals/ 条目。
