import { useQuery } from "@tanstack/react-query"
import { createFileRoute } from "@tanstack/react-router"
import { useMemo } from "react"

import {
  AlertsService,
  ProductsService,
  SalesPerformanceService,
} from "@/client"
import { AgentEntryCard } from "@/components/Dashboard/AgentEntryCard"
import { AlertSummaryCard } from "@/components/Dashboard/AlertSummaryCard"
import { DemoDataBadge } from "@/components/Dashboard/DemoDataBadge"
import { MetricCard } from "@/components/Dashboard/MetricCard"
import { ProductPerformanceTable } from "@/components/Dashboard/ProductPerformanceTable"
import { SalesTrendChart } from "@/components/Dashboard/SalesTrendChart"
import useAuth from "@/hooks/useAuth"
import { extractErrorMessage } from "@/utils"

export const Route = createFileRoute("/_layout/")({
  component: Dashboard,
  head: () => ({
    meta: [
      {
        title: "Dashboard - FastAPI Template",
      },
    ],
  }),
})

function toDateString(date: Date): string {
  return date.toISOString().slice(0, 10)
}

function useDateRange() {
  return useMemo(() => {
    const dateTo = new Date()
    const dateFrom = new Date(dateTo)
    dateFrom.setDate(dateFrom.getDate() - 29)
    return { date_from: toDateString(dateFrom), date_to: toDateString(dateTo) }
  }, [])
}

function Dashboard() {
  const { user: currentUser } = useAuth()
  const dateRange = useDateRange()

  const summaryQuery = useQuery({
    queryKey: ["dashboard", "sales-summary", dateRange],
    queryFn: async () =>
      (
        await SalesPerformanceService.performanceSalesSummaryEndpoint({
          query: dateRange,
        })
      ).data,
  })

  const rankQuery = useQuery({
    queryKey: ["dashboard", "rank-products", dateRange],
    queryFn: async () =>
      (
        await SalesPerformanceService.performanceRankProductsEndpoint({
          query: {
            ...dateRange,
            sort_by: "revenue",
            sort_order: "desc",
            limit: 5,
          },
        })
      ).data,
  })

  const topProduct = rankQuery.data?.items[0] ?? null

  const trendQuery = useQuery({
    queryKey: ["dashboard", "product-trend", topProduct?.product_id, dateRange],
    queryFn: async () =>
      (
        await SalesPerformanceService.performanceProductTrendEndpoint({
          path: { product_id: topProduct!.product_id },
          query: dateRange,
        })
      ).data,
    enabled: topProduct !== null,
  })

  const alertsQuery = useQuery({
    queryKey: ["dashboard", "alerts"],
    queryFn: async () =>
      (
        await AlertsService.listAlertsRoute({
          query: { status: "open", limit: 5 },
        })
      ).data,
  })

  const productsQuery = useQuery({
    queryKey: ["dashboard", "products", "demo-check"],
    queryFn: async () =>
      (
        await ProductsService.listProducts({
          query: { limit: 100 },
        })
      ).data,
  })

  const isDemo =
    productsQuery.data?.data.some((product) => product.is_demo) ?? false

  return (
    <div className="flex flex-col gap-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl truncate max-w-sm">
            Hi, {currentUser?.full_name || currentUser?.email} 👋
          </h1>
          <p className="text-sm text-muted-foreground">
            数据截至 {new Date().toLocaleString("zh-CN")}
          </p>
        </div>
        <DemoDataBadge isDemo={isDemo} />
      </div>

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <MetricCard
          title="总销售额"
          value={summaryQuery.data ? summaryQuery.data.total_revenue : null}
          unit={summaryQuery.data?.currency}
          loading={summaryQuery.isLoading}
        />
        <MetricCard
          title="总销量"
          value={
            summaryQuery.data
              ? String(summaryQuery.data.total_units_sold)
              : null
          }
          loading={summaryQuery.isLoading}
        />
        <MetricCard
          title="订单数"
          value={
            summaryQuery.data ? String(summaryQuery.data.order_count) : null
          }
          loading={summaryQuery.isLoading}
        />
        <MetricCard
          title="在售商品数"
          value={
            summaryQuery.data ? String(summaryQuery.data.product_count) : null
          }
          loading={summaryQuery.isLoading}
        />
      </div>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <SalesTrendChart
          trend={trendQuery.data ?? null}
          productTitle={topProduct?.title ?? null}
          loading={rankQuery.isLoading || trendQuery.isLoading}
        />
        <div className="space-y-2">
          <a href="/alerts" className="text-sm text-primary hover:underline">
            查看全部告警
          </a>
          <AlertSummaryCard
            alerts={alertsQuery.data?.data ?? []}
            loading={alertsQuery.isLoading}
            error={
              alertsQuery.error ? extractErrorMessage(alertsQuery.error) : null
            }
          />
        </div>
      </div>

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <ProductPerformanceTable
          items={rankQuery.data?.items ?? []}
          loading={rankQuery.isLoading}
          error={rankQuery.error ? extractErrorMessage(rankQuery.error) : null}
        />
        <AgentEntryCard />
      </div>
    </div>
  )
}
