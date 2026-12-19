import { useQuery, useQueryClient } from "@tanstack/react-query"
import { createFileRoute, Link } from "@tanstack/react-router"
import { useEffect, useState } from "react"
import { type ApprovalStatus, ApprovalsService } from "@/client"
import { ApprovalDetail } from "@/components/Approvals/ApprovalDetail"
import { approvalStatus, formatUtc } from "@/components/Approvals/display"
import { Button } from "@/components/ui/button"
import { Card, CardContent } from "@/components/ui/card"
import useAuth from "@/hooks/useAuth"

export const Route = createFileRoute("/_layout/approvals")({
  component: ApprovalPage,
  head: () => ({ meta: [{ title: "审批中心" }] }),
})

const pageSize = 20

function ApprovalPage() {
  const { user } = useAuth()
  return user ? (
    <ApprovalCenter key={user.id} accountId={user.id} />
  ) : (
    <p role="status">正在加载账户…</p>
  )
}

function ApprovalCenter({ accountId }: { accountId: string }) {
  const client = useQueryClient()
  const [status, setStatus] = useState<ApprovalStatus | "">("pending")
  const [page, setPage] = useState(0)
  const [selected, setSelected] = useState<string>()
  const scope = ["approval-center", accountId]
  const requests = useQuery({
    queryKey: [...scope, "list", status, page],
    queryFn: async ({ signal }) =>
      (
        await ApprovalsService.listApprovalRequestsEndpoint({
          query: {
            status: status || undefined,
            limit: pageSize,
            skip: page * pageSize,
          },
          signal,
        })
      ).data,
    refetchInterval: 10_000,
    retry: false,
  })
  const count = requests.data?.count
  useEffect(() => {
    // 审批完成后待办页可能变空，将分页回收到最后一页。
    if (count !== undefined)
      setPage((current) =>
        Math.min(current, Math.max(0, Math.ceil(count / pageSize) - 1)),
      )
  }, [count])

  return (
    <div className="space-y-5">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold">审批中心</h1>
        <div className="flex gap-2">
          <Button asChild variant="outline">
            <Link to="/pricing">定价方案</Link>
          </Button>
          <Button
            variant="outline"
            onClick={() => void client.invalidateQueries({ queryKey: scope })}
          >
            刷新状态
          </Button>
        </div>
      </header>
      <div className="grid items-start gap-4 lg:grid-cols-[minmax(15rem,1fr)_minmax(0,2fr)]">
        <Card>
          <CardContent className="space-y-3">
            <label className="flex items-center justify-between gap-2 text-sm">
              审批状态
              <select
                className="rounded-md border bg-background p-2"
                value={status}
                onChange={(event) => {
                  setStatus(event.target.value as ApprovalStatus | "")
                  setPage(0)
                }}
              >
                <option value="">全部状态</option>
                {Object.entries(approvalStatus).map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
            {requests.isError ? (
              <p role="alert">审批列表加载失败，请刷新重试。</p>
            ) : requests.isPending ? (
              <p role="status">正在加载审批请求…</p>
            ) : (
              requests.data.data.length === 0 && <p>暂无符合条件的审批请求</p>
            )}
            {requests.data?.data.map((request) => (
              <button
                type="button"
                key={request.id}
                aria-pressed={selected === request.id}
                className="block w-full rounded-md border p-3 text-left hover:bg-muted aria-pressed:border-primary aria-pressed:bg-muted"
                onClick={() => setSelected(request.id)}
              >
                <span className="block font-medium">
                  {request.action_type === "price_adjust"
                    ? "商品调价"
                    : "促销发布"}{" "}
                  · {approvalStatus[request.status]}
                </span>
                <span className="block break-all text-sm text-muted-foreground">
                  {request.target_id}
                </span>
                <span className="text-xs text-muted-foreground">
                  {formatUtc(request.created_at)}
                </span>
              </button>
            ))}
            <div className="flex items-center justify-between gap-1">
              <Button
                variant="outline"
                size="sm"
                disabled={page === 0}
                onClick={() => setPage(page - 1)}
              >
                上一页
              </Button>
              <span className="text-xs">第 {page + 1} 页</span>
              <Button
                variant="outline"
                size="sm"
                disabled={!count || (page + 1) * pageSize >= count}
                onClick={() => setPage(page + 1)}
              >
                下一页
              </Button>
            </div>
          </CardContent>
        </Card>
        {selected ? (
          <ApprovalDetail
            key={selected}
            accountId={accountId}
            requestId={selected}
          />
        ) : (
          <p className="p-4 text-muted-foreground">
            选择一条请求查看审批详情。
          </p>
        )}
      </div>
    </div>
  )
}
