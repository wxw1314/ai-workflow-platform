import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { act, fireEvent, render, screen } from "@testing-library/react"
import { afterEach, expect, it, vi } from "vitest"
import { AlertsService, MonitoringTasksService } from "@/client"
import { Alerts } from "@/components/Monitoring/Alerts"
import { MonitoringTasks } from "@/components/Monitoring/MonitoringTasks"

afterEach(() => vi.restoreAllMocks())
function show(component: React.ReactNode) {
  return render(
    <QueryClientProvider
      client={
        new QueryClient({ defaultOptions: { queries: { retry: false } } })
      }
    >
      {component}
    </QueryClientProvider>,
  )
}
const task = {
  id: "t1",
  name: "价格检查",
  status: "active",
  task_type: "price_monitor",
  target_id: "p1",
  frequency_minutes: 30,
  config_version: 1,
}
it("暂停需确认，防止重复提交并读取服务端状态", async () => {
  vi.spyOn(
    MonitoringTasksService,
    "tasksListMonitoringTasks",
  ).mockResolvedValue({ data: { data: [task], count: 1 } } as never)
  const detail = vi
    .spyOn(MonitoringTasksService, "tasksGetMonitoringTask")
    .mockResolvedValue({ data: task } as never)
  vi.spyOn(
    MonitoringTasksService,
    "tasksListMonitoringTaskRuns",
  ).mockResolvedValue({ data: { data: [], count: 0 } } as never)
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(false)
  let done!: () => void
  const pause = vi
    .spyOn(MonitoringTasksService, "tasksPauseMonitoringTask")
    .mockImplementation(
      () =>
        new Promise<void>((resolve) => {
          done = resolve
        }) as never,
    )
  show(<MonitoringTasks accountId="owner" />)
  fireEvent.click(await screen.findByText("查看任务 价格检查"))
  const button = await screen.findByText("暂停任务")
  fireEvent.click(button)
  expect(pause).not.toHaveBeenCalled()
  confirm.mockReturnValue(true)
  fireEvent.click(button)
  fireEvent.click(button)
  expect(pause).toHaveBeenCalledTimes(1)
  expect(button).toBeDisabled()
  detail.mockResolvedValue({ data: { ...task, status: "paused" } } as never)
  await act(async () => done())
  expect(await screen.findByText("恢复任务")).toBeVisible()
})

it("告警证据按文本渲染，处理后采用服务端状态", async () => {
  const alert = {
    id: "a1",
    task_id: "t1",
    rule_key: "价格异常",
    severity: "critical",
    status: "open",
    evidence: { content: '<img src=x onerror="alert(1)">' },
  }
  vi.spyOn(AlertsService, "listAlertsRoute").mockResolvedValue({
    data: { data: [alert], count: 1 },
  } as never)
  const detail = vi
    .spyOn(AlertsService, "getAlertRoute")
    .mockResolvedValue({ data: alert } as never)
  const resolve = vi
    .spyOn(AlertsService, "resolveAlertRoute")
    .mockResolvedValue({ data: { ...alert, status: "resolved" } } as never)
  vi.spyOn(window, "confirm").mockReturnValue(true)
  show(<Alerts accountId="owner" />)
  fireEvent.click(await screen.findByText("价格异常 · 严重 · 待处理"))
  expect(await screen.findByText(/onerror/)).toBeVisible()
  expect(document.querySelector("img")).toBeNull()
  detail.mockResolvedValue({ data: { ...alert, status: "resolved" } } as never)
  fireEvent.click(screen.getByText("标记已解决"))
  expect(await screen.findByText("价格异常 · 已解决")).toBeVisible()
  expect(resolve).toHaveBeenCalledTimes(1)
})

it("切换账号后使用独立缓存，权限丢失时隐藏详情", async () => {
  const list = vi.spyOn(AlertsService, "listAlertsRoute").mockResolvedValue({
    data: {
      data: [
        { id: "a", rule_key: "旧账号告警", status: "open", severity: "info" },
      ],
      count: 1,
    },
  } as never)
  vi.spyOn(AlertsService, "getAlertRoute").mockRejectedValue({
    response: { status: 404 },
  })
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  const view = render(
    <QueryClientProvider client={client}>
      <Alerts key="first" accountId="first" />
    </QueryClientProvider>,
  )
  fireEvent.click(await screen.findByText("旧账号告警 · 提示 · 待处理"))
  expect(await screen.findByRole("alert")).toHaveTextContent("告警不可访问")
  list.mockResolvedValue({ data: { data: [], count: 0 } } as never)
  view.rerender(
    <QueryClientProvider client={client}>
      <Alerts key="second" accountId="second" />
    </QueryClientProvider>,
  )
  expect(await screen.findByText("暂无符合条件的告警")).toBeVisible()
  expect(screen.queryByText(/旧账号告警/)).toBeNull()
})
