import { useQuery, useQueryClient } from "@tanstack/react-query"
import { useRef, useState } from "react"
import { type AlertStatus, AlertsService } from "@/client"
import { formatUtc } from "@/components/Approvals/display"
import { Button } from "@/components/ui/button"
import { Card, CardContent } from "@/components/ui/card"

const statuses = { open: "待处理", acknowledged: "已确认", resolved: "已解决" }
const severities = { info: "提示", warning: "警告", critical: "严重" }

export function Alerts({ accountId }: { accountId: string }) {
  const client = useQueryClient()
  const scope = ["alerts", accountId]
  const [status, setStatus] = useState<AlertStatus | "">("")
  const [page, setPage] = useState(0)
  const [selected, setSelected] = useState("")
  const alerts = useQuery({
    queryKey: [...scope, "list", status, page],
    queryFn: async ({ signal }) =>
      (
        await AlertsService.listAlertsRoute({
          query: { status: status || undefined, skip: page * 20, limit: 20 },
          signal,
        })
      ).data,
    refetchInterval: 10000,
    retry: false,
  })
  return (
    <div className="space-y-4">
      <header className="flex justify-between gap-3">
        <h1 className="text-2xl font-semibold">告警中心</h1>
        <Button
          variant="outline"
          onClick={() => void client.invalidateQueries({ queryKey: scope })}
        >
          刷新状态
        </Button>
      </header>
      <label>
        处理状态{" "}
        <select
          className="rounded border bg-background p-2"
          value={status}
          onChange={(event) => {
            setStatus(event.target.value as AlertStatus | "")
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
      {alerts.isError ? (
        <p role="alert">无法读取告警，请刷新重试。</p>
      ) : alerts.isPending ? (
        <p role="status">正在加载告警…</p>
      ) : (
        <>
          {alerts.data.data.length === 0 && <p>暂无符合条件的告警</p>}
          <div className="grid gap-3 md:grid-cols-2">
            {alerts.data.data.map((alert) => (
              <button
                type="button"
                className="rounded border p-4 text-left hover:bg-muted"
                key={alert.id}
                onClick={() => setSelected(alert.id)}
              >
                <span className="block font-semibold">
                  {alert.rule_key} · {severities[alert.severity]} ·{" "}
                  {statuses[alert.status]}
                </span>
                <span className="block text-sm">
                  最近发现 {formatUtc(alert.last_seen_at)} · 累计{" "}
                  {alert.occurrence_count} 次
                </span>
              </button>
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
              第 {page + 1} 页 · 共 {alerts.data.count} 项
            </span>
            <Button
              variant="outline"
              disabled={(page + 1) * 20 >= alerts.data.count}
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
        <AlertDetail key={selected} accountId={accountId} alertId={selected} />
      )}
    </div>
  )
}

function AlertDetail({
  accountId,
  alertId,
}: {
  accountId: string
  alertId: string
}) {
  const client = useQueryClient()
  const scope = ["alerts", accountId]
  const path = { alert_id: alertId }
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const lock = useRef(false)
  const detail = useQuery({
    queryKey: [...scope, "detail", alertId],
    queryFn: async ({ signal }) =>
      (await AlertsService.getAlertRoute({ path, signal })).data,
    refetchInterval: 10000,
    retry: false,
  })
  async function update(action: "acknowledge" | "resolve") {
    if (lock.current || !detail.isSuccess || detail.data.status === "resolved")
      return
    if (
      !window.confirm(
        action === "resolve"
          ? "确定将此告警标记为已解决吗？"
          : "确定确认此告警吗？",
      )
    )
      return
    lock.current = true
    setBusy(true)
    setError("")
    try {
      if (action === "acknowledge")
        await AlertsService.acknowledgeAlertRoute({ path })
      else await AlertsService.resolveAlertRoute({ path })
    } catch {
      setError("操作结果未确认，请刷新核对处理状态。")
    } finally {
      // 服务端状态决定可用动作，操作后同时刷新列表和详情。
      await client.invalidateQueries({ queryKey: scope })
      lock.current = false
      setBusy(false)
    }
  }
  if (detail.isError)
    return <p role="alert">告警不可访问，可能已删除或权限发生变化。</p>
  if (!detail.data) return <p role="status">正在加载告警详情…</p>
  const alert = detail.data
  return (
    <Card>
      <CardContent className="space-y-3">
        <h2 className="font-semibold">
          {alert.rule_key} · {statuses[alert.status]}
        </h2>
        <p className="break-all">监控任务 {alert.task_id}</p>
        <p>
          首次发现 {formatUtc(alert.created_at)} · 最近发现{" "}
          {formatUtc(alert.last_seen_at)}
        </p>
        <p>
          确认时间 {formatUtc(alert.acknowledged_at)} · 解决时间{" "}
          {formatUtc(alert.resolved_at)}
        </p>
        <h3 className="font-medium">告警证据</h3>
        <pre className="whitespace-pre-wrap break-all text-sm">
          {alert.evidence == null
            ? "未记录证据"
            : JSON.stringify(alert.evidence, null, 2)}
        </pre>
        <div className="flex gap-3">
          {alert.status === "open" && (
            <Button disabled={busy} onClick={() => void update("acknowledge")}>
              确认告警
            </Button>
          )}
          {alert.status !== "resolved" && (
            <Button
              variant="outline"
              disabled={busy}
              onClick={() => void update("resolve")}
            >
              标记已解决
            </Button>
          )}
        </div>
        {error && <p role="alert">{error}</p>}
      </CardContent>
    </Card>
  )
}
