import { useQuery } from "@tanstack/react-query"
import { useMemo } from "react"
import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts"
import {
  type CompetitorSnapshotPublic,
  CompetitorSnapshotsService,
} from "@/client"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Skeleton } from "@/components/ui/skeleton"

const FRESHNESS_DAYS = 7
const PAGE_SIZE = 100

interface PriceHistoryChartProps {
  competitorProductId: string
}

export function PriceHistoryChart({
  competitorProductId,
}: PriceHistoryChartProps) {
  const { start, end } = useMemo(() => {
    const now = new Date()
    const s = new Date(now)
    s.setDate(s.getDate() - 90)
    return {
      start: s.toISOString(),
      end: now.toISOString(),
    }
  }, [])

  const { data, isLoading, isError } = useQuery({
    queryKey: ["competitor-snapshots", competitorProductId, start, end],
    retry: false,
    retryOnMount: false,
    refetchOnWindowFocus: false,
    staleTime: 60_000,
    queryFn: async ({ signal }) => {
      const snapshots: CompetitorSnapshotPublic[] = []
      let total = 0
      do {
        const { data: page } =
          await CompetitorSnapshotsService.snapshotsListCompetitorSnapshots({
            path: { competitor_product_id: competitorProductId },
            query: { start, end, skip: snapshots.length, limit: PAGE_SIZE },
            signal,
          })
        if (!page) throw new Error("Missing snapshot history response")
        snapshots.push(...page.data)
        total = page.count
        if (page.data.length === 0) break
      } while (snapshots.length < total)
      return { data: snapshots, count: total }
    },
  })

  if (isLoading) {
    return (
      <Skeleton data-testid="price-history-skeleton" className="h-48 w-full" />
    )
  }
  if (isError) {
    return <p className="text-sm text-destructive py-2">加载价格历史失败</p>
  }

  const snapshots = data?.data ?? []
  if (snapshots.length === 0) {
    return (
      <p className="text-sm text-muted-foreground py-4">暂无价格历史数据</p>
    )
  }

  const byCurrency = new Map<string, { date: string; price: number | null }[]>()
  for (const s of snapshots) {
    if (!byCurrency.has(s.currency)) byCurrency.set(s.currency, [])
    byCurrency.get(s.currency)!.push({
      date: s.observed_at.slice(0, 10),
      price: s.status === "ok" && s.price !== null ? parseFloat(s.price) : null,
    })
  }

  const staleMs = FRESHNESS_DAYS * 24 * 60 * 60 * 1000

  return (
    <div className="space-y-3">
      {Array.from(byCurrency.entries()).map(([currency, points]) => {
        const collectedList = snapshots
          .filter((s) => s.currency === currency)
          .map((s) => s.collected_at)
          .sort()
        const lastCollected = collectedList[collectedList.length - 1]
        const isStale =
          lastCollected !== undefined &&
          Date.now() - new Date(lastCollected).getTime() > staleMs

        return (
          <Card key={currency}>
            <CardHeader className="pb-2 pt-3 px-4">
              <CardTitle className="text-sm flex items-center gap-2">
                价格历史 · {currency}
                {isStale && (
                  <span className="text-xs font-normal text-amber-500">
                    ⚠ 超过 {FRESHNESS_DAYS} 天未更新
                  </span>
                )}
              </CardTitle>
            </CardHeader>
            <CardContent className="px-4 pb-3">
              <ResponsiveContainer width="100%" height={180}>
                <LineChart data={points}>
                  <CartesianGrid strokeDasharray="3 3" />
                  <XAxis dataKey="date" tick={{ fontSize: 11 }} />
                  <YAxis tick={{ fontSize: 11 }} width={60} />
                  <Tooltip />
                  <Line
                    type="linear"
                    dataKey="price"
                    stroke="#2563eb"
                    dot={false}
                    connectNulls={false}
                  />
                </LineChart>
              </ResponsiveContainer>
            </CardContent>
          </Card>
        )
      })}
    </div>
  )
}
