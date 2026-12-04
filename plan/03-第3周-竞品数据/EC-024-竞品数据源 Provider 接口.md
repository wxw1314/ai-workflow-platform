# 竞品数据源 Provider 接口

- **计划 ID：** EC-024
- **所属阶段：** 第3周
- **优先级：** P1
- **依赖：** EC-020, EC-021
- **状态：** 已完成（2026-12-04）

## 1. 目标与用户价值

将数据来源与业务模型解耦，便于后续替换授权数据源。

## 2. 功能范围

### 本次包含
- 定义统一 Provider 输入/输出协议。
- 输出标准化价格、币种、来源、时间、状态和错误。
- 明确同步/异步边界与超时。

### 本次不包含
- 不重建现有 FastAPI、Agent、RAG、SSE、Checkpointer、Milvus 或前端基础设施。
- 不实现本文件未列出的相邻业务功能。

## 3. 现有能力复用与代码检查

复用当前 HTTP 客户端、重试和配置体系；不新增不必要框架。

Codex 必须先检查当前仓库真实代码、模型、路由、迁移和测试；不得凭计划臆造文件路径或重复造轮子。

## 4. 数据与接口

Provider Protocol/抽象、标准 DTO 和错误类型。

## 5. 业务规则与边界条件

Provider 不拥有业务写权限；不允许传入任意目标 URL；每个来源需独立限流和超时。

## 6. 安全、权限与隐私

SSRF 防护、域名 allowlist、TLS 校验、密钥服务端保存；禁止绕过平台访问限制。

## 7. 人工审核 / 人工介入

采集只写本地快照；外部业务写操作不属于 Provider。

## 8. 异常与恢复

来源超时、429、数据结构变化、空结果和部分字段缺失。

## 9. 测试要求

契约测试、超时/限流测试、恶意 URL 拒绝测试。

## 10. 验收标准

Provider 可替换，业务层不依赖特定平台字段。

## 11. Codex 执行约束

1. 先只读检查并汇报现状、差异、拟修改文件和风险。
2. 等待确认后，仅实施本计划范围。
3. 先补测试，再实现或同步实现；不得删除已有测试来通过检查。
4. 不得修改自动生成的 OpenAPI SDK 文件；如 API schema 变化，按项目既定流程重新生成。
5. 汇报实际修改文件、迁移、测试命令和真实测试结果。

## 12. 验收记录

- 实际修改：新增 `backend/app/domains/competitors/provider_schemas.py`、`provider.py`、`provider_http.py` 与 `backend/tests/ecommerce/test_competitor_provider.py`（91 个用例）；更新 `plan/architecture/file-index.md`。未改模型、路由、迁移、`core/config.py` 与前端生成物，无 OpenAPI schema 变化。
- 测试结果：`ruff check` 通过；`tests/ecommerce/test_competitor_provider.py` 91 passed；完整 `tests/ecommerce/` 465 passed、退出码 0（EC-023 后基线 374 + 本 EC 新增 91）。
- 未解决问题：DNS rebinding 窗口（解析后校验 + 禁止重定向缓解）；限流为进程内实现；未实现真实平台适配器；未接入调度与 `record_snapshot` 端到端编排；`ProviderConfig` 无环境变量装载；全部改动未 commit。
- 验收结论：用户于 2026-12-04 确认验收通过。详见 `plan/completed/03-第3周-竞品数据/EC-024-完成总结.md`。

## 阶段拆分评估（执行前）

- 由执行工具按 `00-项目总览/03-阶段拆分与低Token执行规则.md` 评估；不要求固定拆分。
- 简单任务可单阶段；跨模块、复杂集成或高风险任务才拆成可独立验收的阶段。
- 本 EC 特殊建议：待执行前结合真实代码和依赖确认；不得仅为降低单次 Context 而增加重复读取/文档。

## 跨会话上下文复用

- 开始前阅读 `plan/README.md`、本 EC、`plan/architecture/README.md`，再按本功能需要选择具体架构档案。
- 阅读 `plan/completed/README.md`，只读取本 EC 直接依赖或明确需要复用的历史总结；不得默认全量读取。
- 若本 EC 已有阶段交接，先读取 `plan/handoffs/` 下对应 EC 的最新 handoff。
- 优先通过 `architecture/file-index.md` 定位文件；索引是导航，仍需核验目标文件当前是否存在及是否变化。
- 已核验且未变化的文件可复用既有结论；代码、分支、依赖或配置发生变化时，重新检查受影响文件及必要调用方。
- 不得默认全仓库扫描；不得为节省 Token 跳过权限、安全、迁移和测试检查。
- 阶段结束更新 handoff；整个 EC 验收后更新 completed 总结及受影响的 architecture 档案。

