import { useQuery, useQueryClient } from "@tanstack/react-query"
import { useRef, useState } from "react"
import { ApprovalsService } from "@/client"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Label } from "@/components/ui/label"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { approvalStatus, formatUtc } from "./display"

type Decision = "approve" | "reject" | "execute"

const actionLabels = {
  submit: "提交",
  approve: "批准",
  reject: "拒绝",
  expire: "过期",
  begin_execution: "开始执行",
  succeed: "执行成功",
  fail: "执行失败",
}

const executionLabels = {
  running: "执行中",
  succeeded: "执行成功",
  failed: "执行失败",
  unknown: "结果未知，待核查",
}

function fields(value: unknown) {
  return new Map<string, unknown>(
    value && typeof value === "object" && !Array.isArray(value)
      ? Object.entries(value)
      : [],
  )
}

function display(value: unknown) {
  if (value === undefined) return "未记录"
  if (typeof value === "string") return value
  return JSON.stringify(value, null, 2)
}

export function ApprovalDetail({
  accountId,
  requestId,
}: {
  accountId: string
  requestId: string
}) {
  const client = useQueryClient()
  const scope = ["approval-center", accountId]
  const detailKey = [...scope, "detail", requestId]
  const path = { request_id: requestId }
  const detail = useQuery({
    queryKey: detailKey,
    queryFn: async ({ signal }) =>
      (await ApprovalsService.getApprovalRequestEndpoint({ path, signal }))
        .data,
    refetchInterval: 10_000,
    retry: false,
  })
  const history = useQuery({
    queryKey: [...detailKey, "actions"],
    queryFn: async ({ signal }) =>
      (await ApprovalsService.listApprovalActionsEndpoint({ path, signal }))
        .data,
    enabled: detail.isSuccess,
    refetchInterval: 10_000,
    retry: false,
  })
  const executions = useQuery({
    queryKey: [...detailKey, "executions"],
    queryFn: async ({ signal }) =>
      (await ApprovalsService.listExecutionsEndpoint({ path, signal })).data,
    enabled: detail.isSuccess,
    refetchInterval: 10_000,
    retry: false,
  })
  const [reason, setReason] = useState("")
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState("")
  const locked = useRef(false)
  const reasonLength = Array.from(reason.trim()).length

  async function submit(decision: Decision) {
    const current = detail.data
    if (locked.current || !detail.isSuccess || !current) return
    if (decision === "execute" ? !current.can_execute : !current.can_review)
      return
    if (decision === "reject" && (!reasonLength || reasonLength > 500)) return

    // 同步锁覆盖 React 重新渲染前的连续点击，服务端仍负责并发冲突与执行幂等。
    locked.current = true
    setBusy(true)
    setMessage("")
    try {
      if (decision === "approve") {
        await ApprovalsService.approveRequestEndpoint({ path })
      } else if (decision === "reject") {
        await ApprovalsService.rejectRequestEndpoint({
          path,
          body: { reason: reason.trim() },
        })
        setReason("")
      } else {
        // 使用审批请求派生的服务端默认幂等键。
        await ApprovalsService.executeRequestEndpoint({ path })
      }
    } catch (error) {
      const status =
        (
          error as
            | { status?: number; response?: { status?: number } }
            | undefined
        )?.response?.status ??
        (error as { status?: number } | undefined)?.status
      setMessage(
        status === 409
          ? "请求状态、有效期或目标数据已变化，请核对最新详情。"
          : status === 403 || status === 404
            ? "当前账号无法对此请求执行该操作。"
            : "提交结果未确认，请刷新并核对审批与执行记录。",
      )
    } finally {
      // 无论成功、冲突或连接中断，都以重新读取的服务端状态更新界面。
      await client.invalidateQueries({ queryKey: scope })
      locked.current = false
      setBusy(false)
    }
  }

  const request = detail.data
  if (detail.isError || !request) {
    return (
      <Card>
        <CardContent>
          {detail.isError ? (
            <div role="alert">
              <p>审批详情无法读取，记录可能不存在或当前账号无权查看。</p>
              <Button variant="outline" onClick={() => void detail.refetch()}>
                重新读取
              </Button>
            </div>
          ) : (
            <p role="status">正在加载审批详情…</p>
          )}
        </CardContent>
      </Card>
    )
  }

  const before = fields(request.payload.before)
  const after = fields(request.payload.after)
  const keys = [...new Set([...before.keys(), ...after.keys()])]
  const dataTime = request.payload.data_timestamp
  const impact = request.payload.impact
  const target = request.target_type === "product" ? "商品" : "促销活动"

  return (
    <Card className="min-w-0">
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2">
          {request.action_type === "price_adjust" ? "商品调价" : "促销发布"}
          <Badge variant="secondary">{approvalStatus[request.status]}</Badge>
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-6">
        {request.deadline_passed && <p role="status">审批时限已过</p>}
        <dl className="grid gap-3 text-sm sm:grid-cols-2">
          {[
            ["目标", `${target} · ${request.target_id}`],
            [
              "影响范围",
              impact === undefined
                ? `此请求涉及 1 个${target}。经营影响未记录。`
                : display(impact),
            ],
            ["请求人", request.requester_id],
            ["审批人", request.approver_id ?? "未记录"],
            [
              "业务数据时间（提交记录）",
              formatUtc(typeof dataTime === "string" ? dataTime : undefined),
            ],
            ["审批创建时间", formatUtc(request.created_at)],
            ["有效期至", formatUtc(request.expires_at)],
            ["审批决定时间", formatUtc(request.decided_at)],
            ["审批理由", request.reason ?? "未记录"],
            ["风险说明", display(request.payload.risk ?? undefined)],
            ["变更说明", display(request.payload.note ?? undefined)],
          ].map(([name, value]) => (
            <div key={name}>
              <dt className="text-muted-foreground">{name}</dt>
              <dd className="break-all whitespace-pre-wrap">{value}</dd>
            </div>
          ))}
        </dl>
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>变更字段</TableHead>
              <TableHead>变更前</TableHead>
              <TableHead>变更后</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {keys.map((key) => (
              <TableRow key={key}>
                <TableCell>
                  {key === "price" ? "价格" : key === "status" ? "状态" : key}
                </TableCell>
                <TableCell className="whitespace-pre-wrap break-all">
                  {display(before.get(key))}
                </TableCell>
                <TableCell className="whitespace-pre-wrap break-all">
                  {display(after.get(key))}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
        {request.can_review && (
          <div className="space-y-3">
            {request.requester_id === accountId && (
              <p>此请求由你提交，自批会写入审计记录。</p>
            )}
            <Label htmlFor="rejection-reason">拒绝理由</Label>
            <textarea
              className="block w-full rounded-md border bg-background p-2 text-sm"
              id="rejection-reason"
              value={reason}
              maxLength={500}
              disabled={busy}
              onChange={(event) => setReason(event.target.value)}
            />
            <div className="flex gap-2">
              <Button disabled={busy} onClick={() => void submit("approve")}>
                批准
              </Button>
              <Button
                variant="outline"
                disabled={busy || !reasonLength || reasonLength > 500}
                onClick={() => void submit("reject")}
              >
                拒绝
              </Button>
            </div>
          </div>
        )}
        {request.can_execute && (
          <Button
            disabled={
              busy ||
              executions.isError ||
              !executions.isSuccess ||
              executions.data.data.length > 0
            }
            onClick={() => void submit("execute")}
          >
            执行已批准请求
          </Button>
        )}
        {message && <p role="alert">{message}</p>}
        <section className="space-y-2">
          <h3 className="font-semibold">执行记录</h3>
          {executions.isError ? (
            <p role="alert">执行记录加载失败，请刷新重试。</p>
          ) : executions.isPending ? (
            <p role="status">正在加载…</p>
          ) : (
            executions.data.data.length === 0 && <p>暂无执行记录</p>
          )}
          {executions.data?.data.map((run) => (
            <div className="rounded-md border p-3 text-sm" key={run.id}>
              <p>
                {executionLabels[run.status]} · {run.adapter_key}
              </p>
              <p>
                开始时间 {formatUtc(run.started_at)} · 结束时间{" "}
                {formatUtc(run.finished_at)}
              </p>
              {run.external_ref && (
                <p className="break-all">执行编号 {run.external_ref}</p>
              )}
              {run.error_message && (
                <p className="break-all">{run.error_message}</p>
              )}
            </div>
          ))}
        </section>
        <section className="space-y-2">
          <h3 className="font-semibold">审计记录</h3>
          {history.isError ? (
            <p role="alert">审计记录加载失败，请刷新重试。</p>
          ) : history.isPending ? (
            <p role="status">正在加载…</p>
          ) : (
            history.data.data.length === 0 && <p>暂无审计记录</p>
          )}
          {history.data?.data.map((event) => (
            <div className="rounded-md border p-3 text-sm" key={event.id}>
              <p>
                {actionLabels[event.kind]}
                {event.from_status &&
                  ` · ${approvalStatus[event.from_status]} → `}
                {event.to_status && approvalStatus[event.to_status]}
                {event.self_approved && " · 自批"}
              </p>
              <p>
                {formatUtc(event.created_at)} · {event.actor_id ?? "系统"}
              </p>
              {event.reason && <p className="break-all">{event.reason}</p>}
            </div>
          ))}
        </section>
      </CardContent>
    </Card>
  )
}
