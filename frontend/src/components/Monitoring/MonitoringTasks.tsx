import { useQuery, useQueryClient } from "@tanstack/react-query"
import { useRef, useState } from "react"
import {
  CompetitorProductsService,
  type MonitoringTaskStatus,
  MonitoringTasksService,
  type MonitoringTaskType,
  ProductsService,
} from "@/client"
import { formatUtc } from "@/components/Approvals/display"
import { Button } from "@/components/ui/button"
import { Card, CardContent } from "@/components/ui/card"

const statuses = { active: "运行中", paused: "已暂停" }
const taskTypes: Record<MonitoringTaskType, string> = {
  price_monitor: "竞品价格监控",
  metric_monitor: "经营指标监控",
}
type MetricKey = "revenue" | "units_sold" | "visits" | "conversion_rate"
type SeverityKey = "info" | "warning" | "critical"
const metrics: Record<MetricKey, string> = {
  revenue: "收入",
  units_sold: "销量",
  visits: "访客数",
  conversion_rate: "转化率",
}
const severities: Record<SeverityKey, string> = {
  info: "提示",
  warning: "警告",
  critical: "严重",
}
const MIN_FREQUENCY = 15
const MAX_FREQUENCY = 1440
const MIN_POLL_MS = 60_000 // 最短 1 分钟，给调度器执行留余量

/** 距某个 ISO 时间还剩多少毫秒，最少 MIN_POLL_MS。 */
function msUntil(isoString: string): number {
  return Math.max(new Date(isoString).getTime() - Date.now(), MIN_POLL_MS)
}
const runStatuses = {
  running: "运行中",
  succeeded: "成功",
  failed: "失败",
  skipped: "已跳过",
}

function CreateTaskForm({
  accountId,
  onCreated,
}: {
  accountId: string
  onCreated: () => void
}) {
  const [taskType, setTaskType] = useState<MonitoringTaskType>("metric_monitor")
  const [name, setName] = useState("")
  const [targetId, setTargetId] = useState("")
  const [frequency, setFrequency] = useState("30")
  // 阈值字段按任务类型分组；百分数为数值语义，10 表示 10%
  const [dropPct, setDropPct] = useState("")
  const [risePct, setRisePct] = useState("")
  const [metric, setMetric] = useState<MetricKey>("revenue")
  const [metricDropPct, setMetricDropPct] = useState("")
  const [severity, setSeverity] = useState<SeverityKey>("warning")
  const [fieldError, setFieldError] = useState("")
  const [busy, setBusy] = useState(false)
  const [submitError, setSubmitError] = useState("")

  const products = useQuery({
    queryKey: ["products-for-monitor", accountId],
    queryFn: async ({ signal }) =>
      (await ProductsService.listProducts({ query: { limit: 100 }, signal }))
        .data,
    enabled: taskType === "metric_monitor",
    retry: false,
  })

  const competitorProducts = useQuery({
    queryKey: ["competitor-products-for-monitor", accountId],
    queryFn: async ({ signal }) =>
      (
        await CompetitorProductsService.productsListCompetitorProducts({
          query: { limit: 100 },
          signal,
        })
      ).data,
    enabled: taskType === "price_monitor",
    retry: false,
  })

  const targetOptions =
    taskType === "metric_monitor"
      ? (products.data?.data ?? []).map((p) => ({
          id: p.id,
          label: p.title ?? p.id,
        }))
      : (competitorProducts.data?.data ?? []).map((cp) => ({
          id: cp.id,
          label: cp.display_name,
        }))

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault()
    setFieldError("")
    setSubmitError("")

    if (!name.trim()) {
      setFieldError("请填写任务名称")
      return
    }
    if (!targetId) {
      setFieldError("请选择监控目标")
      return
    }
    const freq = Number(frequency)
    if (
      !Number.isInteger(freq) ||
      freq < MIN_FREQUENCY ||
      freq > MAX_FREQUENCY
    ) {
      setFieldError(
        `运行频率需在 ${MIN_FREQUENCY} 到 ${MAX_FREQUENCY} 分钟之间`,
      )
      return
    }
    // 结构化阈值序列化为后端 threshold_config；全部留空则为 null。
    // 只校验当前任务类型对应的字段，避免已卸载分支的残留值阻塞提交。
    const parseThreshold = (raw: string): number | null | undefined => {
      const text = raw.trim()
      if (!text) return undefined
      const value = Number(text)
      if (!Number.isFinite(value) || value <= 0) return null // null 表示非法
      return value
    }

    let thresholdConfig: Record<string, unknown> | null = null
    if (taskType === "price_monitor") {
      const drop = parseThreshold(dropPct)
      const rise = parseThreshold(risePct)
      if (drop === null || rise === null) {
        setFieldError("触发阈值需为大于 0 的数字")
        return
      }
      if (drop !== undefined || rise !== undefined) {
        thresholdConfig = {
          ...(drop !== undefined && { drop_pct: drop }),
          ...(rise !== undefined && { rise_pct: rise }),
          severity,
        }
      }
    } else {
      const drop = parseThreshold(metricDropPct)
      if (drop === null) {
        setFieldError("触发阈值需为大于 0 的数字")
        return
      }
      if (drop !== undefined) {
        thresholdConfig = { metric, drop_pct: drop, severity }
      }
    }

    setBusy(true)
    try {
      await MonitoringTasksService.tasksCreateMonitoringTask({
        body: {
          task_type: taskType,
          target_id: targetId,
          name: name.trim(),
          frequency_minutes: freq,
          threshold_config: thresholdConfig,
        },
      })
      onCreated()
    } catch {
      setSubmitError("创建失败，请重试。")
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card>
      <CardContent>
        <form className="space-y-4" onSubmit={(e) => void handleSubmit(e)}>
          <h2 className="font-semibold">新建监控任务</h2>
          <div className="flex flex-col gap-1">
            <label htmlFor="create-task-name">任务名称</label>
            <input
              id="create-task-name"
              className="rounded border bg-background p-2"
              maxLength={200}
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
          </div>
          <div className="flex flex-col gap-1">
            <label htmlFor="create-task-type">任务类型</label>
            <select
              id="create-task-type"
              className="rounded border bg-background p-2"
              value={taskType}
              onChange={(e) => {
                setTaskType(e.target.value as MonitoringTaskType)
                setTargetId("")
                // 两种类型的阈值语义不同，切换时清空，避免隐藏分支的
                // 残留值被静默丢弃或在提交时产生误导性校验错误
                setDropPct("")
                setRisePct("")
                setMetricDropPct("")
                setSeverity("warning")
              }}
            >
              {Object.entries(taskTypes).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </div>
          <div className="flex flex-col gap-1">
            <label htmlFor="create-task-target">监控目标</label>
            <select
              id="create-task-target"
              className="rounded border bg-background p-2"
              value={targetId}
              onChange={(e) => setTargetId(e.target.value)}
            >
              <option value="">请选择</option>
              {targetOptions.map((opt) => (
                <option key={opt.id} value={opt.id}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>
          <div className="flex flex-col gap-1">
            <label htmlFor="create-task-freq">运行频率（分钟）</label>
            <input
              id="create-task-freq"
              type="text"
              inputMode="numeric"
              className="rounded border bg-background p-2"
              value={frequency}
              onChange={(e) => setFrequency(e.target.value)}
            />
          </div>
          {taskType === "price_monitor" ? (
            <>
              <div className="flex flex-col gap-1">
                <label htmlFor="threshold-drop-pct">
                  价格下跌触发阈值（%）
                </label>
                <input
                  id="threshold-drop-pct"
                  type="text"
                  inputMode="decimal"
                  className="rounded border bg-background p-2"
                  placeholder="如 10 表示跌超 10% 时告警，留空不判断"
                  value={dropPct}
                  onChange={(e) => setDropPct(e.target.value)}
                />
              </div>
              <div className="flex flex-col gap-1">
                <label htmlFor="threshold-rise-pct">
                  价格上涨触发阈值（%）
                </label>
                <input
                  id="threshold-rise-pct"
                  type="text"
                  inputMode="decimal"
                  className="rounded border bg-background p-2"
                  placeholder="如 20 表示涨超 20% 时告警，留空不判断"
                  value={risePct}
                  onChange={(e) => setRisePct(e.target.value)}
                />
              </div>
            </>
          ) : (
            <>
              <div className="flex flex-col gap-1">
                <label htmlFor="threshold-metric">监控指标</label>
                <select
                  id="threshold-metric"
                  className="rounded border bg-background p-2"
                  value={metric}
                  onChange={(e) => setMetric(e.target.value as MetricKey)}
                >
                  {Object.entries(metrics).map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </select>
              </div>
              <div className="flex flex-col gap-1">
                <label htmlFor="threshold-metric-drop">下跌触发阈值（%）</label>
                <input
                  id="threshold-metric-drop"
                  type="text"
                  inputMode="decimal"
                  className="rounded border bg-background p-2"
                  placeholder="如 20 表示较上一日跌超 20% 时告警，留空不判断"
                  value={metricDropPct}
                  onChange={(e) => setMetricDropPct(e.target.value)}
                />
              </div>
            </>
          )}
          <div className="flex flex-col gap-1">
            <label htmlFor="threshold-severity">告警级别</label>
            <select
              id="threshold-severity"
              className="rounded border bg-background p-2"
              value={severity}
              onChange={(e) => setSeverity(e.target.value as SeverityKey)}
            >
              {Object.entries(severities).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </div>
          {fieldError && (
            <p role="alert" className="text-destructive text-sm">
              {fieldError}
            </p>
          )}
          {submitError && (
            <p role="alert" className="text-destructive text-sm">
              {submitError}
            </p>
          )}
          <Button type="submit" disabled={busy}>
            保存任务
          </Button>
        </form>
      </CardContent>
    </Card>
  )
}

export function MonitoringTasks({ accountId }: { accountId: string }) {
  const client = useQueryClient()
  const scope = ["monitoring-tasks", accountId]
  const [status, setStatus] = useState<MonitoringTaskStatus | "">("")
  const [page, setPage] = useState(0)
  const [selected, setSelected] = useState("")
  const [creating, setCreating] = useState(false)
  const tasks = useQuery({
    queryKey: [...scope, status, page],
    queryFn: async ({ signal }) =>
      (
        await MonitoringTasksService.tasksListMonitoringTasks({
          query: { status: status || undefined, skip: page * 20, limit: 20 },
          signal,
        })
      ).data,
    // 按当前页最早到来的 next_run_at 对齐刷新；全部暂停时停止轮询。
    // 新建/恢复的任务在首次运行前没有 next_run_at，此时回退到兜底间隔，
    // 否则首次运行结果永远看不到。
    refetchInterval: (query) => {
      const rows = query.state.data?.data ?? []
      const active = rows.filter((t) => t.status === "active")
      if (active.length === 0) return false
      const nexts = active
        .filter((t) => t.next_run_at)
        .map((t) => new Date(t.next_run_at as string).getTime())
      if (nexts.length < active.length) return MIN_POLL_MS
      return Math.max(Math.min(...nexts) - Date.now(), MIN_POLL_MS)
    },
    retry: false,
  })
  return (
    <div className="space-y-4">
      <header className="flex flex-wrap justify-between gap-3">
        <h1 className="text-2xl font-semibold">监控任务</h1>
        <div className="flex gap-2">
          <Button
            variant="outline"
            onClick={() => void client.invalidateQueries({ queryKey: scope })}
          >
            刷新状态
          </Button>
          <Button onClick={() => setCreating((v) => !v)}>新建监控任务</Button>
        </div>
      </header>
      {creating && (
        <CreateTaskForm
          accountId={accountId}
          onCreated={() => {
            setCreating(false)
            void client.invalidateQueries({ queryKey: scope })
          }}
        />
      )}
      <label>
        任务状态{" "}
        <select
          className="rounded border bg-background p-2"
          value={status}
          onChange={(event) => {
            setStatus(event.target.value as MonitoringTaskStatus | "")
            setPage(0)
            setSelected("")
          }}
        >
          <option value="">全部</option>
          {Object.entries(statuses).map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
      </label>
      {tasks.isError ? (
        <p role="alert">无法加载任务，请刷新重试。</p>
      ) : tasks.isPending ? (
        <p role="status">正在加载任务…</p>
      ) : (
        <>
          {tasks.data.data.length === 0 && <p>暂无监控任务</p>}
          <div className="grid gap-3 md:grid-cols-2">
            {tasks.data.data.map((task) => (
              <Card key={task.id}>
                <CardContent className="space-y-2">
                  <h2 className="font-semibold">
                    {task.name} · {statuses[task.status]}
                  </h2>
                  <p className="break-all text-sm">
                    {task.task_type === "price_monitor"
                      ? "竞品价格监控"
                      : "经营指标监控"}{" "}
                    · {task.target_id}
                  </p>
                  <p className="text-sm">
                    每 {task.frequency_minutes} 分钟 · 配置版本{" "}
                    {task.config_version}
                  </p>
                  <p className="text-sm">
                    最近运行 {formatUtc(task.last_run_at)}
                  </p>
                  <p className="text-sm">
                    下次运行{" "}
                    {task.next_run_at
                      ? formatUtc(task.next_run_at)
                      : task.status === "paused"
                        ? "已暂停"
                        : "等待调度"}
                  </p>
                  <Button
                    variant="outline"
                    onClick={() => setSelected(task.id)}
                  >
                    查看任务 {task.name}
                  </Button>
                </CardContent>
              </Card>
            ))}
          </div>
          <div className="flex items-center gap-3">
            <Button
              variant="outline"
              disabled={page === 0}
              onClick={() => {
                setPage(page - 1)
                setSelected("")
              }}
            >
              上一页
            </Button>
            <span>
              第 {page + 1} 页 · 共 {tasks.data.count} 项
            </span>
            <Button
              variant="outline"
              disabled={(page + 1) * 20 >= tasks.data.count}
              onClick={() => {
                setPage(page + 1)
                setSelected("")
              }}
            >
              下一页
            </Button>
          </div>
        </>
      )}
      {selected && (
        <TaskDetail key={selected} accountId={accountId} taskId={selected} />
      )}
    </div>
  )
}

function TaskDetail({
  accountId,
  taskId,
}: {
  accountId: string
  taskId: string
}) {
  const client = useQueryClient()
  const scope = ["monitoring-tasks", accountId]
  const path = { task_id: taskId }
  const [runPage, setRunPage] = useState(0)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const lock = useRef(false)
  const task = useQuery({
    queryKey: [...scope, "detail", taskId],
    queryFn: async ({ signal }) =>
      (await MonitoringTasksService.tasksGetMonitoringTask({ path, signal }))
        .data,
    // 在这个任务的 next_run_at 时刻刷一次；已暂停则停止轮询
    refetchInterval: (query) => {
      const data = query.state.data
      if (!data || data.status === "paused" || !data.next_run_at) return false
      return msUntil(data.next_run_at)
    },
    retry: false,
  })
  const runs = useQuery({
    // 依赖详情查询的刷新时刻：详情按 next_run_at 拉取一次，运行记录随之
    // 重新拉取。这样重叠跳过（skipped）的记录也能出现，且不需要独立轮询。
    queryKey: [...scope, "runs", taskId, runPage, task.dataUpdatedAt],
    queryFn: async ({ signal }) =>
      (
        await MonitoringTasksService.tasksListMonitoringTaskRuns({
          path,
          query: { skip: runPage * 20, limit: 20 },
          signal,
        })
      ).data,
    enabled: task.isSuccess,
    // 调度器可能尚未收尾，存在运行中记录时短暂轮询直到出现终态
    refetchInterval: (query) =>
      query.state.data?.data.some((run) => run.status === "running")
        ? 15_000
        : false,
    retry: false,
  })
  async function toggle() {
    if (lock.current || !task.isSuccess) return
    const action = task.data.status === "active" ? "暂停" : "恢复"
    if (!window.confirm(`确定${action}任务「${task.data.name}」吗？`)) return
    lock.current = true
    setBusy(true)
    setError("")
    try {
      if (task.data.status === "active")
        await MonitoringTasksService.tasksPauseMonitoringTask({ path })
      else await MonitoringTasksService.tasksResumeMonitoringTask({ path })
    } catch {
      setError("操作结果未确认，请刷新核对任务状态。")
    } finally {
      // 调度器可能尚未完成上一轮运行，任务和运行记录均重新向服务端查询。
      await client.invalidateQueries({ queryKey: scope })
      lock.current = false
      setBusy(false)
    }
  }
  if (task.isError)
    return <p role="alert">任务不可访问，可能已删除或权限发生变化。</p>
  if (!task.data) return <p role="status">正在加载任务详情…</p>
  return (
    <Card>
      <CardContent className="space-y-3">
        <h2 className="font-semibold">
          {task.data.name} · {statuses[task.data.status]}
        </h2>
        <pre className="overflow-auto whitespace-pre-wrap break-all text-sm">
          {task.data.threshold_config == null
            ? "未设置阈值"
            : JSON.stringify(task.data.threshold_config, null, 2)}
        </pre>
        <Button
          disabled={busy || !task.isSuccess}
          onClick={() => void toggle()}
        >
          {task.data.status === "active" ? "暂停任务" : "恢复任务"}
        </Button>
        {error && <p role="alert">{error}</p>}
        <h3 className="font-semibold">运行记录</h3>
        {runs.isError ? (
          <p role="alert">无法读取运行记录，请刷新重试。</p>
        ) : runs.isPending ? (
          <p role="status">正在加载…</p>
        ) : (
          <>
            {runs.data.data.length === 0 && <p>暂无运行记录</p>}
            {runs.data.data.map((run) => (
              <div className="rounded border p-3 text-sm" key={run.id}>
                <p>
                  {runStatuses[run.status]} · {formatUtc(run.triggered_at)}
                </p>
                <p>结束时间 {formatUtc(run.finished_at)}</p>
                <p className="whitespace-pre-wrap break-all">
                  {run.result_summary ?? "暂无运行摘要"}
                </p>
              </div>
            ))}
            <div className="flex gap-3">
              <Button
                variant="outline"
                disabled={runPage === 0}
                onClick={() => setRunPage(runPage - 1)}
              >
                上一页记录
              </Button>
              <Button
                variant="outline"
                disabled={(runPage + 1) * 20 >= runs.data.count}
                onClick={() => setRunPage(runPage + 1)}
              >
                下一页记录
              </Button>
            </div>
          </>
        )}
      </CardContent>
    </Card>
  )
}
