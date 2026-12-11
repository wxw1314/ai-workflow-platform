# EC-053 经营分析对话与报告交接

- 日期为 2026-12-10。
- 分支为 `master`。实施前工作区干净，本阶段改动保留在工作区。
- 2026-12-10 用户确认验收通过，本交接已归档至 [EC-053 完成总结](../completed/06-第6周-前端评测与交付/EC-053-完成总结.md)。

## 本阶段变更

- `frontend/src/routes/_layout/analysis.tsx` 区分完成、主动停止、失败和断连。失败或停止可以在原会话重试。流式执行期间锁定会话切换，历史请求按会话取消，刷新后从授权会话列表恢复选中项。
- `frontend/src/components/Analysis/{stream.ts,ReportCard.tsx}` 实现有界 SSE 解析、事件 ID 去重和报告解码。证据可展开查看来源、口径、业务时段和采集时间。模型文字按纯文本并作为待核验解读展示，指标卡采用可信证据数值。
- `backend/app/domains/analysis/{analysis_agent_service.py,report_evidence.py}` 和 `backend/app/api/routes/analysis_agent.py` 从当前轮经授权的单商品销售汇总、双期销售对比、竞品快照和竞品比价结果构造证据，SSE 与历史采用同一逻辑。过期和冲突有标记。没有迁移或生成 SDK 变更。
- `frontend/tests/unit/analysis/{AnalysisPage,ReportCard}.test.tsx`、`frontend/tests/unit/analysis/stream.test.ts` 和 `backend/tests/ecommerce/test_report_evidence.py` 覆盖断连和取消、乱序和重复、历史隔离、报告安全、证据来源和历史一致性。

## 验证

- 在 `frontend` 执行 `bun run test:unit`，50 项通过。
- 在 `frontend` 执行 `bun run build`，构建通过。Vite 报告依赖中的模块指令警告。
- 使用 `node /tmp/ec053_chrome.cjs /Users/xiaowan/projects/ai-workflow-platform` 启动无头 Chrome 和模拟 API。销量诊断、竞品分析两项通过，覆盖提交、工具状态、来源展开与刷新恢复。
- 在临时目录执行 `/Users/xiaowan/projects/ai-workflow-platform/.venv/bin/python /tmp/ec053_backend_checks.py /Users/xiaowan/projects/ai-workflow-platform/backend`，104 项通过。脚本以 `pytest --noconftest -p no:cacheprovider -q` 运行报告证据、SSE、报告与证据契约、Agent 服务和历史提取测试，使用占位配置和 Milvus 客户端替身。
- Ruff 检查本次 Python 文件通过，`git diff --check` 通过。

## 验收边界

- Chrome 使用模拟 API，真实 LLM、真实 PostgreSQL 的跨账号接口与 Checkpointer 联调待验证。
- 失败重试会向原会话发起一次新分析。断连时，原请求可能已经写入 Checkpointer。
- 报告推荐为文本。审批创建需要明确的动作类型、目标及结构化参数，当前分析页保留建议展示。
