# EC-051 最新阶段交接

- EC / 阶段 / 状态：EC-051，单阶段实现结束，待用户验收
- 日期：2026-12-10
- Git 分支与工作区状态：`master`，开始时工作区和暂存区干净，本次变更均未暂存或提交。

## 当前目标与完成情况

登录后通过侧栏「商品与销售」进入 `/products`，按平台、状态筛选并分页。打开商品查看基本信息、销售趋势与日明细、最新库存快照和关联促销。销售日期沿用店铺业务日，促销单独使用明确标注的 UTC 日期，两者最多选 366 天。金额按接口字符串显示，库存数量保留已知的 0，空值显示未知。

## 本阶段变化

- 新增 [商品列表路由](../../../frontend/src/routes/_layout/products.tsx)、[商品详情路由](../../../frontend/src/routes/_layout/products_.$productId.tsx)及 [商品页面组件](../../../frontend/src/components/Products/)。
- 更新 [侧栏入口](../../../frontend/src/components/Sidebar/AppSidebar.tsx)、[侧栏选中状态](../../../frontend/src/components/Sidebar/Main.tsx)和 [趋势图标题参数](../../../frontend/src/components/Dashboard/SalesTrendChart.tsx)，由 Vite 插件生成 [路由树](../../../frontend/src/routeTree.gen.ts)。
- 新增 [商品页面单测](../../../frontend/tests/unit/products/ProductPages.test.tsx)和本交接。后端、数据库迁移和生成 OpenAPI SDK 无变更。
- React Query 按当前账户、筛选、页码、商品及日期隔离查询，并向 SDK 传递取消信号。详情通过商品读取后再启动销售、库存和促销查询。403 沿用全局登录跳转，404 显示商品不可用。

```mermaid
flowchart LR
    Nav["侧栏"] --> List["商品列表和分页"]
    List --> Detail["商品详情"]
    List --> Query["React Query 与生成 SDK"]
    Detail --> Query
    Query --> API["FastAPI 只读接口"]
    API --> Scope["服务端认证与商品归属校验"]
```

## 验证

- `cd frontend && bun --no-env-file run test:unit` 通过，7 个测试文件、27 个用例。EC-051 新增 7 个用例，覆盖筛选分页、请求竞态、日期上限、促销 UTC 边界、金额与库存展示、403/404。
- `cd frontend && ../node_modules/.bin/tsc -p tsconfig.build.json` 通过。随后通过 `node --input-type=module` 调用 Vite `build({ envDir: false, build: { outDir, emptyOutDir: false } })`，生产构建输出到临时目录，构建成功。打包器报告 React Compiler 依赖的模块指令警告。
- `node /tmp/ec051-browser-smoke.mjs` 在无头 Chrome 中使用模拟 API 验证侧栏、列表、详情路由、趋势图、库存、返回列表和 404，通过。首次启动受沙箱限制，获准启动后修正了测试对缺失模板图标的处理。
- 修改范围内 Biome 检查和 `git diff --check` 通过。已核对本交接引用的启动、架构和演示脚本文件存在。未启动真实 FastAPI 和 PostgreSQL 服务执行联调。

## 演示步骤

1. 通过 [开发环境说明](../../../development.md)和 [前端启动说明](../../../frontend/README.md#quick-start)启动服务。完整组件关系见 [项目架构地图](../../architecture/project-map.md)。
2. 在已初始化的本地演示数据库中，从 `backend` 运行 `uv run python scripts/seed_demo_dataset.py` 生成合成数据。用本地演示数据所属账户登录。[演示脚本](../../../backend/scripts/seed_demo_dataset.py)
3. 点击「商品与销售」，筛选平台并翻页，打开任一有订单的演示商品。将销售、促销范围设为 2026-10-01 至 2026-10-31，核对日明细、库存和活动。演示数据日期以 [生成器](../../../backend/app/domains/sales/demo_dataset.py)为准。

## 下一步

使用本地演示数据完成真实接口联调和用户验收。
