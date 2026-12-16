# 独立监控进程

监控调度从 FastAPI 生命周期中移出。API 可启动多个 worker，负责认证、任务配置和结果查询；`monitoring-worker` 使用同一代码镜像，以独立单实例进程调用 Service，执行采集、快照写入和阈值告警。两个进程通过 PostgreSQL 中的任务及结果通信，不互相调用 HTTP。

## 本地启动

先完成已有数据库迁移和服务端配置。分别在两个终端的 `backend/` 目录运行：

```bash
# 终端一：API，可使用多个 worker。
uv run fastapi run --workers 4

# 终端二：独立监控进程，只运行一个实例。
uv run python -m app.workers.monitoring
```

只启动 API 时，可以创建和查询任务，但不会自动执行采集及告警评估。worker 不依赖 HTTP 端口，也不初始化 Agent、Checkpointer 或 LLM 客户端。当前仓库仍统一使用 Settings，因此配置项沿用后端既有要求。

## Docker Compose

`compose.yml` 已包含 `monitoring-worker`，与 backend 共用镜像及基础配置，单独注入淘宝采集配置，不对外暴露端口。

基础配置及 `compose.deploy.yml` 显式指定 API 使用四个 worker。普通 `docker compose up` 会自动合并 `compose.override.yml`，其中的 `fastapi dev` 将 API 切换为单进程热更新；此开发命令不能用来验证多 worker 部署。

```bash
# 开发模式：API 单进程热更新，另有一个独立监控进程。
# 数据库准备步骤仍按项目既有流程执行。
docker compose up -d --build backend monitoring-worker

# 查看 worker 状态与日志。
docker compose ps monitoring-worker
docker compose logs -f monitoring-worker
```

多 worker 部署时显式指定文件，排除自动加载的开发 override：

```bash
docker compose -f compose.yml -f compose.deploy.yml up -d --build backend monitoring-worker
```

启动后用以下命令检查 API 日志，应看到四条子服务进程启动记录；`compose ps` 显示的是容器数量，一个 API 容器内可以有四个 worker：

```bash
docker compose -f compose.yml -f compose.deploy.yml logs backend
```

修改 worker 源码或配置后需要重建或重启对应服务；开发模式下 backend 的热重载不会自动重启独立 worker。替换旧版本时，必须一并更新 API 和 worker，避免旧 API 仍启动嵌入式调度器。

## 执行规则

- API 创建任务、恢复任务时，把 `next_run_at` 设为当前时间加任务频率；修改活跃任务频率时重新计算。暂停任务清空 `next_run_at`。
- worker 每轮最多读取 20 个到期任务，串行执行后等待 5 秒再次扫描。积压时会增加执行延迟，扫描周期不是准点执行保证。
- 执行前使用 PostgreSQL 行锁复核任务状态及到期时间，创建运行记录，并推进下次执行时间。网络请求期间释放普通业务数据库会话。
- 老版本 active 任务的 `next_run_at` 若为 NULL，首次扫描视为到期；不会把每次重启都当作重新计算所有任务时间的机会。
- 价格任务：采集成功 → 保存历史快照 → 评估规则 → 持久化告警。关闭外部采集时仍可分析已有快照。采集失败时记录运行失败，停止本轮价格告警评估。
- 暂停不会撤销已发出的只读采集；执行中暂停或变更配置后，跳过本轮旧配置的告警评估。
- UI 继续通过已认证的 API 查询运行记录、快照和告警；worker 从数据库任务读取 owner_id，Service 校验目标对象归属。

## 单实例与异常恢复

独立进程通过一条专用 PostgreSQL 连接持有会话级 advisory lock。第二个 worker 获取不到锁会退出；失效连接或连接身份变化会使 worker 停止领取任务。需要直连 PostgreSQL 或使用会话池，不能经过事务级连接池。

锁连接用于进程协调，业务查询和网络请求使用其他短会话；锁连接采用 AUTOCOMMIT，不保持长事务。正常退出主动解锁，连接断开时由 PostgreSQL 释放锁。

单次任务的异步执行超时为 120 秒。收到 SIGTERM / SIGINT 后完成当前任务，不再领取新任务；Compose 为退出预留 130 秒。若进程被强制终止，下次扫描会将超过 180 秒的 running 监控记录标记失败，解除对后续执行的阻塞；恢复不早于该时间且受扫描积压影响。

此方案适用于 API 多 worker + 一个监控执行进程，不提供分布式执行或严格的“恰好一次”保证。已有快照幂等逻辑继续生效；淘宝调用是外部读操作。进程故障时采集批次仍可能留有 running 状态，监控运行恢复不会猜测或改写其他来源的采集批次。

## 淘宝配置

仅在服务端配置，不在 UI 或请求参数中传入凭据：

| 变量 | 含义 |
|---|---|
| TAOBAO_COLLECTION_ENABLED | 默认 false，设为 true 才调用官方接口 |
| TAOBAO_APP_KEY | 应用标识 |
| TAOBAO_APP_SECRET | 签名密钥 |
| TAOBAO_SESSION | 授权场景所需凭据，按应用实际权限配置 |

更改淘宝配置后重启 `monitoring-worker`。`item.price` 按商品接口原始价格口径保存，不代表券后价或指定 SKU 实付价。真实接口权限与价格口径仍需部署方联调确认。
