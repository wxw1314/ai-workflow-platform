import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import type { ProductRankItem } from "@/client"
import { ProductPerformanceTable } from "@/components/Dashboard/ProductPerformanceTable"

const items: ProductRankItem[] = [
  {
    product_id: "p1",
    sku: "SKU-001",
    title: "爆款商品 A",
    platform: "taobao",
    currency: "CNY",
    total_revenue: "1000.00",
    total_units_sold: 20,
    order_count: 10,
  },
  {
    product_id: "p2",
    sku: "SKU-002",
    title: "商品 B",
    platform: "tmall",
    currency: "CNY",
    total_revenue: "500.00",
    total_units_sold: 5,
    order_count: 3,
  },
]

describe("ProductPerformanceTable", () => {
  it("renders a row per ranked product", () => {
    render(
      <ProductPerformanceTable items={items} loading={false} error={null} />,
    )
    expect(screen.getByText("爆款商品 A")).toBeInTheDocument()
    expect(screen.getByText("商品 B")).toBeInTheDocument()
    expect(screen.getByText("SKU-001")).toBeInTheDocument()
  })

  it("shows a loading skeleton while loading", () => {
    render(<ProductPerformanceTable items={[]} loading error={null} />)
    expect(
      screen.getByTestId("product-performance-skeleton"),
    ).toBeInTheDocument()
  })

  it("shows an empty state when there are no items", () => {
    render(<ProductPerformanceTable items={[]} loading={false} error={null} />)
    expect(screen.getByText("暂无商品销售数据")).toBeInTheDocument()
  })

  it("shows an error state when the request failed", () => {
    render(
      <ProductPerformanceTable items={[]} loading={false} error="加载失败" />,
    )
    expect(screen.getByText("加载失败")).toBeInTheDocument()
    expect(screen.queryByText("暂无商品销售数据")).not.toBeInTheDocument()
  })
})
