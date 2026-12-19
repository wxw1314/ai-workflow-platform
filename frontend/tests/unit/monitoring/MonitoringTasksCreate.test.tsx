import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import {
  CompetitorProductsService,
  MonitoringTasksService,
  ProductsService,
} from "@/client"
import { MonitoringTasks } from "@/components/Monitoring/MonitoringTasks"

const emptyList = { data: [], count: 0 }

function renderPage() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <QueryClientProvider client={client}>
      <MonitoringTasks accountId="owner-1" />
    </QueryClientProvider>,
  )
}

function mocks() {
  const list = vi.spyOn(MonitoringTasksService, "tasksListMonitoringTasks")
  const products = vi.spyOn(ProductsService, "listProducts")
  const competitorProducts = vi.spyOn(
    CompetitorProductsService,
    "productsListCompetitorProducts",
  )
  list.mockResolvedValue({ data: emptyList } as never)
  products.mockResolvedValue({
    data: { data: [{ id: "product-1", title: "自有商品甲" }], count: 1 },
  } as never)
  competitorProducts.mockResolvedValue({
    data: {
      data: [{ id: "cp-1", display_name: "竞品商品乙" }],
      count: 1,
    },
  } as never)
  return { list, products, competitorProducts }
}

beforeEach(() => vi.restoreAllMocks())

describe("监控任务页面", () => {
  it("通过表单创建经营指标监控任务并提交正确字段", async () => {
    const { products } = mocks()
    const create = vi
      .spyOn(MonitoringTasksService, "tasksCreateMonitoringTask")
      .mockResolvedValue({ data: { id: "task-1" } } as never)
    renderPage()
    expect(await screen.findByText("暂无监控任务")).toBeVisible()
    fireEvent.click(screen.getByRole("button", { name: "新建监控任务" }))
    fireEvent.change(screen.getByLabelText("任务名称"), {
      target: { value: "GMV 异动监控" },
    })
    fireEvent.change(screen.getByLabelText("任务类型"), {
      target: { value: "metric_monitor" },
    })
    const target = await screen.findByLabelText("监控目标")
    await waitFor(() =>
      expect(
        screen.getByRole("option", { name: "自有商品甲" }),
      ).toBeInTheDocument(),
    )
    fireEvent.change(target, { target: { value: "product-1" } })
    fireEvent.change(screen.getByLabelText("运行频率（分钟）"), {
      target: { value: "30" },
    })
    fireEvent.change(screen.getByLabelText("监控指标"), {
      target: { value: "revenue" },
    })
    fireEvent.change(screen.getByLabelText("下跌触发阈值（%）"), {
      target: { value: "20" },
    })
    fireEvent.click(screen.getByRole("button", { name: "保存任务" }))
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1))
    expect(create).toHaveBeenCalledWith(
      expect.objectContaining({
        body: {
          task_type: "metric_monitor",
          target_id: "product-1",
          name: "GMV 异动监控",
          frequency_minutes: 30,
          threshold_config: {
            metric: "revenue",
            drop_pct: 20,
            severity: "warning",
          },
        },
      }),
    )
    expect(products).toHaveBeenCalled()
  })

  it("任务类型切换为竞品价格监控时从竞品商品中选择目标", async () => {
    const { competitorProducts } = mocks()
    const create = vi
      .spyOn(MonitoringTasksService, "tasksCreateMonitoringTask")
      .mockResolvedValue({ data: { id: "task-2" } } as never)
    renderPage()
    expect(await screen.findByText("暂无监控任务")).toBeVisible()
    fireEvent.click(screen.getByRole("button", { name: "新建监控任务" }))
    fireEvent.change(screen.getByLabelText("任务名称"), {
      target: { value: "竞品降价监控" },
    })
    fireEvent.change(screen.getByLabelText("任务类型"), {
      target: { value: "price_monitor" },
    })
    const target = await screen.findByLabelText("监控目标")
    await waitFor(() =>
      expect(
        screen.getByRole("option", { name: "竞品商品乙" }),
      ).toBeInTheDocument(),
    )
    fireEvent.change(target, { target: { value: "cp-1" } })
    fireEvent.change(screen.getByLabelText("运行频率（分钟）"), {
      target: { value: "60" },
    })
    fireEvent.click(screen.getByRole("button", { name: "保存任务" }))
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1))
    expect(create).toHaveBeenCalledWith(
      expect.objectContaining({
        body: expect.objectContaining({
          task_type: "price_monitor",
          target_id: "cp-1",
          threshold_config: null,
        }),
      }),
    )
    expect(competitorProducts).toHaveBeenCalled()
  })

  it("名称为空、频率越界或阈值非数字时不提交并提示原因", async () => {
    mocks()
    const create = vi
      .spyOn(MonitoringTasksService, "tasksCreateMonitoringTask")
      .mockResolvedValue({ data: { id: "task-3" } } as never)
    renderPage()
    expect(await screen.findByText("暂无监控任务")).toBeVisible()
    fireEvent.click(screen.getByRole("button", { name: "新建监控任务" }))
    fireEvent.click(screen.getByRole("button", { name: "保存任务" }))
    expect(await screen.findByText("请填写任务名称")).toBeVisible()
    expect(create).not.toHaveBeenCalled()

    fireEvent.change(screen.getByLabelText("任务名称"), {
      target: { value: "频率越界" },
    })
    fireEvent.change(screen.getByLabelText("任务类型"), {
      target: { value: "metric_monitor" },
    })
    const target = await screen.findByLabelText("监控目标")
    await waitFor(() =>
      expect(
        screen.getByRole("option", { name: "自有商品甲" }),
      ).toBeInTheDocument(),
    )
    fireEvent.change(target, { target: { value: "product-1" } })
    fireEvent.change(screen.getByLabelText("运行频率（分钟）"), {
      target: { value: "5" },
    })
    fireEvent.click(screen.getByRole("button", { name: "保存任务" }))
    expect(
      await screen.findByText("运行频率需在 15 到 1440 分钟之间"),
    ).toBeVisible()
    expect(create).not.toHaveBeenCalled()

    fireEvent.change(screen.getByLabelText("运行频率（分钟）"), {
      target: { value: "20" },
    })
    fireEvent.change(screen.getByLabelText("下跌触发阈值（%）"), {
      target: { value: "abc" },
    })
    fireEvent.click(screen.getByRole("button", { name: "保存任务" }))
    expect(await screen.findByText("触发阈值需为大于 0 的数字")).toBeVisible()
    expect(create).not.toHaveBeenCalled()
  })

  it("未选择监控目标时不提交", async () => {
    mocks()
    const create = vi
      .spyOn(MonitoringTasksService, "tasksCreateMonitoringTask")
      .mockResolvedValue({ data: { id: "task-4" } } as never)
    renderPage()
    expect(await screen.findByText("暂无监控任务")).toBeVisible()
    fireEvent.click(screen.getByRole("button", { name: "新建监控任务" }))
    fireEvent.change(screen.getByLabelText("任务名称"), {
      target: { value: "缺目标" },
    })
    fireEvent.click(screen.getByRole("button", { name: "保存任务" }))
    expect(await screen.findByText("请选择监控目标")).toBeVisible()
    expect(create).not.toHaveBeenCalled()
  })

  it("价格监控阈值序列化只包含已填字段", async () => {
    mocks()
    const create = vi
      .spyOn(MonitoringTasksService, "tasksCreateMonitoringTask")
      .mockResolvedValue({ data: { id: "task-5" } } as never)
    renderPage()
    expect(await screen.findByText("暂无监控任务")).toBeVisible()
    fireEvent.click(screen.getByRole("button", { name: "新建监控任务" }))
    fireEvent.change(screen.getByLabelText("任务名称"), {
      target: { value: "竞品降价" },
    })
    fireEvent.change(screen.getByLabelText("任务类型"), {
      target: { value: "price_monitor" },
    })
    const target = await screen.findByLabelText("监控目标")
    await waitFor(() =>
      expect(
        screen.getByRole("option", { name: "竞品商品乙" }),
      ).toBeInTheDocument(),
    )
    fireEvent.change(target, { target: { value: "cp-1" } })
    fireEvent.change(screen.getByLabelText("运行频率（分钟）"), {
      target: { value: "30" },
    })
    fireEvent.change(screen.getByLabelText("价格下跌触发阈值（%）"), {
      target: { value: "10" },
    })
    fireEvent.change(screen.getByLabelText("告警级别"), {
      target: { value: "critical" },
    })
    fireEvent.click(screen.getByRole("button", { name: "保存任务" }))
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1))
    expect(create).toHaveBeenCalledWith(
      expect.objectContaining({
        body: expect.objectContaining({
          threshold_config: { drop_pct: 10, severity: "critical" },
        }),
      }),
    )
  })
})

describe("阈值表单边界", () => {
  it("切换任务类型会清空阈值字段，且只校验当前类型的字段", async () => {
    mocks()
    const create = vi
      .spyOn(MonitoringTasksService, "tasksCreateMonitoringTask")
      .mockResolvedValue({ data: { id: "task-6" } } as never)
    renderPage()
    expect(await screen.findByText("暂无监控任务")).toBeVisible()
    fireEvent.click(screen.getByRole("button", { name: "新建监控任务" }))
    fireEvent.change(screen.getByLabelText("任务名称"), {
      target: { value: "切换类型" },
    })
    fireEvent.change(screen.getByLabelText("任务类型"), {
      target: { value: "price_monitor" },
    })
    fireEvent.change(screen.getByLabelText("价格下跌触发阈值（%）"), {
      target: { value: "abc" },
    })
    // 切回指标监控：价格分支的非法输入不应再参与校验
    fireEvent.change(screen.getByLabelText("任务类型"), {
      target: { value: "metric_monitor" },
    })
    const target = await screen.findByLabelText("监控目标")
    await waitFor(() =>
      expect(
        screen.getByRole("option", { name: "自有商品甲" }),
      ).toBeInTheDocument(),
    )
    fireEvent.change(target, { target: { value: "product-1" } })
    fireEvent.click(screen.getByRole("button", { name: "保存任务" }))
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1))
    expect(create).toHaveBeenCalledWith(
      expect.objectContaining({
        body: expect.objectContaining({ threshold_config: null }),
      }),
    )
    expect(
      screen.queryByText("触发阈值需为大于 0 的数字"),
    ).not.toBeInTheDocument()
  })

  it("价格监控同时填写跌幅和涨幅阈值时都提交", async () => {
    mocks()
    const create = vi
      .spyOn(MonitoringTasksService, "tasksCreateMonitoringTask")
      .mockResolvedValue({ data: { id: "task-7" } } as never)
    renderPage()
    expect(await screen.findByText("暂无监控任务")).toBeVisible()
    fireEvent.click(screen.getByRole("button", { name: "新建监控任务" }))
    fireEvent.change(screen.getByLabelText("任务名称"), {
      target: { value: "双向阈值" },
    })
    fireEvent.change(screen.getByLabelText("任务类型"), {
      target: { value: "price_monitor" },
    })
    const target = await screen.findByLabelText("监控目标")
    await waitFor(() =>
      expect(
        screen.getByRole("option", { name: "竞品商品乙" }),
      ).toBeInTheDocument(),
    )
    fireEvent.change(target, { target: { value: "cp-1" } })
    fireEvent.change(screen.getByLabelText("价格下跌触发阈值（%）"), {
      target: { value: "10" },
    })
    fireEvent.change(screen.getByLabelText("价格上涨触发阈值（%）"), {
      target: { value: "15" },
    })
    fireEvent.click(screen.getByRole("button", { name: "保存任务" }))
    await waitFor(() => expect(create).toHaveBeenCalledTimes(1))
    expect(create).toHaveBeenCalledWith(
      expect.objectContaining({
        body: expect.objectContaining({
          threshold_config: { drop_pct: 10, rise_pct: 15, severity: "warning" },
        }),
      }),
    )
  })

  it("任务名称限制 200 字符", async () => {
    mocks()
    renderPage()
    expect(await screen.findByText("暂无监控任务")).toBeVisible()
    fireEvent.click(screen.getByRole("button", { name: "新建监控任务" }))
    expect(screen.getByLabelText("任务名称")).toHaveAttribute(
      "maxLength",
      "200",
    )
  })
})
