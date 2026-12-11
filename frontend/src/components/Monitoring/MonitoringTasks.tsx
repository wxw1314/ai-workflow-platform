import { useQuery, useQueryClient } from "@tanstack/react-query"
import { useRef, useState } from "react"
import { type MonitoringTaskStatus, MonitoringTasksService } from "@/client"
import { formatUtc } from "@/components/Approvals/display"
import { Button } from "@/components/ui/button"
import { Card, CardContent } from "@/components/ui/card"

const statuses = { active: "运行中", paused: "已暂停" }
const runStatuses = {
  running: "运行中",
  succeeded: "成功",
  failed: "失败",
  skipped: "已跳过",
}

export function MonitoringTasks({ accountId }: { accountId: string }) {
  const client = useQueryClient()
  const scope = ["monitoring-tasks", accountId]
  const [status, setStatus] = useState<MonitoringTaskStatus | "">("")
  const [page, setPage] = useState(0)
  const [selected, setSelected] = useState("")
  const tasks = useQuery({
    queryKey: [...scope, status, page],
    queryFn: async ({ signal }) =>
      (
        await MonitoringTasksService.tasksListMonitoringTasks({
          query: { status: status || undefined, skip: page * 20, limit: 20 },
          signal,
        })
      ).data,
    refetchInterval: 10000,
    retry: false,
  })
  return (
    <div className="space-y-4">
      <header className="flex flex-wrap justify-between gap-3">
        <h1 className="text-2xl font-semibold">监控任务</h1>
        <Button
          variant="outline"
          onClick={() => void client.invalidateQueries({ queryKey: scope })}
        >
          刷新状态
        </Button>
      </header>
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
    refetchInterval: 10000,
    retry: false,
  })
  const runs = useQuery({
    queryKey: [...scope, "runs", taskId, runPage],
    queryFn: async ({ signal }) =>
      (
        await MonitoringTasksService.tasksListMonitoringTaskRuns({
          path,
          query: { skip: runPage * 20, limit: 20 },
          signal,
        })
      ).data,
    enabled: task.isSuccess,
    refetchInterval: 10000,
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
