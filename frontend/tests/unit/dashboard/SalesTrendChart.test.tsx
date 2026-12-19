import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import type { ProductTrend } from "@/client"
import { SalesTrendChart } from "@/components/Dashboard/SalesTrendChart"

const trend: ProductTrend = {
  product_id: "p1",
  date_from: "2026-11-01",
  date_to: "2026-11-30",
  days_in_range: 30,
  days_with_orders: 2,
  currency: "CNY",
  points: [
    {
      business_date: "2026-11-01",
      revenue: "100.00",
      units_sold: 2,
      order_count: 1,
    },
    {
      business_date: "2026-11-15",
      revenue: "250.50",
      units_sold: 5,
      order_count: 3,
    },
  ],
}

describe("SalesTrendChart", () => {
  it("labels the chart as the top product's trend, not store-wide", () => {
    render(
      <SalesTrendChart
        trend={trend}
        productTitle="爆款商品 A"
        loading={false}
      />,
    )
    expect(screen.getByText(/爆款商品 A/)).toBeInTheDocument()
    expect(screen.getByText(/销售额最高商品/)).toBeInTheDocument()
  })

  it("renders a loading skeleton while loading", () => {
    render(<SalesTrendChart trend={null} productTitle={null} loading />)
    expect(screen.getByTestId("sales-trend-skeleton")).toBeInTheDocument()
  })

  it("shows an empty state when there are no trend points", () => {
    render(
      <SalesTrendChart
        trend={{ ...trend, points: [] }}
        productTitle="爆款商品 A"
        loading={false}
      />,
    )
    expect(screen.getByText("暂无销售趋势数据")).toBeInTheDocument()
  })

  it("shows an empty state when trend is null and not loading", () => {
    render(<SalesTrendChart trend={null} productTitle={null} loading={false} />)
    expect(screen.getByText("暂无销售趋势数据")).toBeInTheDocument()
  })
})
