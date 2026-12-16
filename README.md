# 电商智能经营分析与决策 Agent

基于 FastAPI Full Stack Template 二次开发的电商 AI 助手，帮助商家分析销售表现、监控竞品价格、生成定价建议并完成人工审批闭环。

## 功能模块

| 模块 | 能力 |
|---|---|
| **商品与销售** | 商品档案管理、订单导入、日指标聚合、库存快照、促销配置 |
| **竞品监控** | 竞品价格快照采集（CSV 导入 / Provider 接口）、价差分析、变化趋势 |
| **经营分析 Agent** | LangGraph 对话 Agent，工具驱动销售诊断 + RAG 知识库，SSE 流式输出 |
| **定价建议** | 成本毛利试算、候选售价情景、透明口径与风险说明 |
| **审批中心** | 调价 / 促销发布的持久化状态机，人工审批→执行→审计全链路 |
| **监控告警** | 采集任务规则配置、异常预警与通知 |
| **知识库** | PDF/TXT/DOCX 上传、向量检索（Milvus），供 Agent 引用 |

## 技术栈

| 层次 | 技术选型 |
|---|---|
| **后端 API** | FastAPI 0.141+、SQLModel、Pydantic、Uvicorn |
| **数据库** | PostgreSQL（主库 + LangGraph Checkpointer） |
| **LLM 编排** | LangChain、LangGraph（StateGraph + ToolNode + AsyncPostgresSaver） |
| **向量检索** | Milvus（1024 维 COSINE）、DashScope Embedding |
| **LLM** | 百佑 Chat API（OpenAI 兼容）、[REDACTED] |
| **前端** | React 18 + TypeScript、TanStack Router + Query、Vite、Tailwind CSS + shadcn/ui |
| **测试** | pytest（后端）、Playwright（前端 E2E） |
| **部署** | Docker Compose（本地 / 自托管）、Traefik（反向代理） |

## 系统架构

```
┌─────────────────────────────────────────────────────────────────┐
│  前端（React）：11 个业务页面 + OpenAPI 生成客户端              │
└────────────────────────┬────────────────────────────────────────┘
                         │ HTTP + SSE
┌────────────────────────▼────────────────────────────────────────┐
│  FastAPI 路由层（28 个路由）                                     │
│    - 认证（JWT + Cookie）、限流、租户隔离（owner_id）           │
├─────────────────────────────────────────────────────────────────┤
│  领域层（app/domains/）                                          │
│    - products、sales、competitors、pricing、approvals、         │
│      monitoring、analysis（6+1 领域）                           │
│    - 每个领域：service → repository → models                    │
├─────────────────────────────────────────────────────────────────┤
│  Agent 层（app/services/agent_service.py）                      │
│    - LangGraph StateGraph + 7 个经营分析工具                    │
│    - SSE 流式事件（tool_start/tool_end/token/report/error）    │
│    - AsyncPostgresSaver（会话状态持久化）                       │
├─────────────────────────────────────────────────────────────────┤
│  RAG 层（app/services/retrieval_service.py）                    │
│    - 文档上传 → 切片 → Embedding → Milvus 写入                  │
│    - 检索：Embedding → Milvus top-k → PostgreSQL 回查 chunk     │
└─────────────────────────────────────────────────────────────────┘
         │                        │                        │
   ┌─────▼─────┐          ┌──────▼──────┐        ┌───────▼────────┐
   │PostgreSQL │          │   Milvus    │        │ 百佑 LLM API   │
   │  (主库)   │          │ (向量检索)  │        │(Claude Sonnet) │
   └───────────┘          └─────────────┘        └────────────────┘
```

详细架构图见 [`docs/architecture.md`](docs/architecture.md)。

## 快速开始

### 本地开发环境

**前置要求：** Docker、uv（Python 包管理）、bun（前端包管理）

1. **启动数据库与邮件服务**：

   ```bash
   docker compose up -d db mailpit
   ```

2. **配置环境变量**：

   复制 `.env.example` 为 `.env`，填写真实值（数据库连接、LLM API Key、Milvus URI 等）。详见 `.env.example` 中的注释。

3. **后端启动**（在 `backend/` 目录）：

   ```bash
   uv sync                          # 安装依赖
   uv run bash scripts/prestart.sh  # 数据库迁移 + 创建超级用户
   uv run fastapi dev               # 启动开发服务器（http://localhost:8000）
   ```

   监控任务需要在另一个终端的 `backend/` 目录运行：

   ```bash
   uv run python -m app.workers.monitoring
   ```

   API 可多 worker 部署，监控进程保持单实例；详见[独立监控进程说明](docs/monitoring-worker.md)。

4. **前端启动**（在项目根目录）：

   ```bash
   bun install       # 安装依赖
   bun run dev       # 启动 Vite 开发服务器（http://localhost:5173）
   ```

5. **访问应用**：

   - 前端：<http://localhost:5173>
   - 后端 API：<http://localhost:8000>
   - API 文档：<http://localhost:8000/docs>
   - Mailpit（本地邮件）：<http://localhost:8025>

6. **生成演示数据**（可选）：

   ```bash
   cd backend
   uv run python scripts/seed_demo_dataset.py      # 商品、订单、指标、库存、促销
   uv run python scripts/seed_demo_competitors.py  # 竞品与价格快照
   ```

   重置选项：`--reset`（需 `FASTAPI_ENV=development` 或 `--allow-reset`）

详细文档：[`development.md`](development.md)

## 演示与面试脚本

四个核心场景演示流程见 [`docs/demo-guide.md`](docs/demo-guide.md)：

1. **销量下降分析**：Agent 诊断销量下滑原因，调用工具获取趋势与竞品数据。
2. **竞品降价响应**：竞品价格变化分析，价差计算，生成定价建议。
3. **定价试算**：商品定价预览，毛利与底线比较，透明口径说明。
4. **审批→执行→审计链**：提交调价审批，人工批准，受控执行，审计日志查询。

## 项目文档

| 文档 | 内容 |
|---|---|
| [`docs/architecture.md`](docs/architecture.md) | 系统架构、技术组件、层间依赖（含 Mermaid 图） |
| [`docs/data-models.md`](docs/data-models.md) | 六领域数据模型（表结构、关系、ERD） |
| [`docs/demo-guide.md`](docs/demo-guide.md) | 演示脚本、模拟数据说明、API 调用示例 |
| [`docs/known-limits.md`](docs/known-limits.md) | 已知限制、Demo Adapter、技术债务 |
| [`docs/decisions.md`](docs/decisions.md) | 核心架构决策记录（ADR 汇总） |
| [`development.md`](development.md) | 本地开发、Docker Compose、前后端构建 |
| [`plan/`](plan/) | 功能计划、验收标准、完成总结（内部开发记录） |

## 测试

后端测试（在 `backend/` 目录）：

```bash
uv run bash scripts/test.sh  # 完整测试套件（1100+ 条用例）
```

Agent 评测（确定性 mock，不调用真实 LLM）：

```bash
uv run python -m pytest tests/ecommerce/test_agent_eval_suite.py
```

前端 E2E 测试（在 `frontend/` 目录）：

```bash
bunx playwright test
```

## 安全说明

- **不提交真实凭据**：`.env` 已在 `.gitignore`，`.env.example` 仅含占位符。
- **Git 历史密钥清理**：当前仓库历史中包含旧密钥，部署前需执行 `git filter-repo` 清理（见 `plan/completed/01-第1周-盘点与建模/EC-001-安全审计清单.md`）。
- **生产部署检查项**：
  - 将 `AUTH_COOKIE_SECURE` 设为 `true`（HTTPS 部署）。
  - 更换 `SECRET_KEY` 为强随机值。
  - 进程内限流改为共享存储（Redis），支持多 worker 部署。
  - LLM 日/月配额尚未实现，需按实际需求补充。

## 许可证

MIT License（继承 FastAPI Full Stack Template）

## 鸣谢

本项目基于 [FastAPI Full Stack Template](https://github.com/fastapi/full-stack-fastapi-template) 构建。
