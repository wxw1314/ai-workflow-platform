# EC-054 最新阶段交接

- 日期为 2026-12-11，用户已验收，交接已结束。
- 当前分支为 `master`。实现对应后端 `3aee86e` 和前端 `7d4fb5c`。

## 当前目标与完成情况

- `/pricing` 按登录用户读取商品、生效成本和费用配置，比较候选售价、毛利与人工输入的毛利底线，展示计算口径、风险及时间信息。试算支持 0% 和 100% 的底线及小额售价产生的大幅负毛利率。
- `/approvals` 提供分页、状态筛选、审批详情、批准、拒绝、执行状态和审计链。用户手动触发审批动作，写请求后重新读取服务端状态。
- 审批详情返回服务端计算的权限与到期提示。新请求可随 payload 保存 UTC 数据时间、影响及风险，并参与 hash。历史请求的缺失字段明确提示。
- 沿用现有数据库结构、受控执行及自批配置。自批开关默认开启，审计链会记录自批。

## 本阶段变化

- 后端新增 `api/routes/pricing.py`、`domains/pricing/preview_service.py` 和定价试算 API 测试。同步更新 API 注册、定价契约、审批详情和 payload 契约、审批服务及审批 API 用例。
- 前端新增 `routes/_layout/{pricing,approvals}.tsx`、`components/Approvals/` 和对应组件测试。更新侧栏并重新生成路由树与 OpenAPI SDK。

## 验证

- `bun run test:unit` 通过 54 项。
- `bun run build` 与 `VITE_API_URL= bun run build` 均通过。Vite 报告既有依赖的模块指令提示。
- `PYTHONPATH=backend .venv/bin/python -m pytest --noconftest -q backend/tests/ecommerce/test_pricing_service.py` 通过 21 项。
- 定向 Ruff、Biome 和 `git diff --check` 通过。
- 使用应用 OpenAPI 和 `bun run generate-client` 重新生成 SDK，生成环境替换了 Milvus 客户端初始化。
- 在隔离 PGlite 数据库初始化历史 Checkpointer 表后，现有 Alembic 迁移成功升级至 `655acfd1f343`。执行 `bash /tmp/ec054-pglite/run-browser.sh /Users/xiaowan/projects/ai-workflow-platform`，Chrome 和 HTTP 定向联调通过，覆盖有效成本及费用、毛利底线边界、商品归属、禁止自批、越权、过期、拒绝理由、重复批准、审计及 Demo 执行。联调环境隔离了 Milvus、Checkpointer 与监控调度器启动。

## 未解决问题与风险

- 执行 `bash /tmp/ec054-pglite/run-tests.sh /Users/xiaowan/projects/ai-workflow-platform` 时，152 项常规后端专项 pytest 均在 fixture 初始化阶段报错。隔离 Checkpointer 与监控启动后的重试仍在首项 fixture 连接 PGlite 时超时。以上常规测试需要原生 PostgreSQL 测试环境补齐，定向 Chrome 与 HTTP 联调已通过。
- 历史请求若缺少提交时的业务数据时间、影响或风险，界面显示缺失信息。

## 验收归档

[EC-054 完成总结](../../completed/06-第6周-前端评测与交付/EC-054-完成总结.md)
