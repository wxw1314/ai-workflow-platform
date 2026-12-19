import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { MetricCard } from "@/components/Dashboard/MetricCard"

describe("MetricCard", () => {
  it("renders title and value", () => {
    render(<MetricCard title="总销售额" value="¥12,345.00" />)
    expect(screen.getByText("总销售额")).toBeInTheDocument()
    expect(screen.getByText("¥12,345.00")).toBeInTheDocument()
  })

  it("renders unit next to value when provided", () => {
    render(<MetricCard title="订单数" value="128" unit="单" />)
    expect(screen.getByText("128")).toBeInTheDocument()
    expect(screen.getByText("单")).toBeInTheDocument()
  })

  it("shows a loading skeleton instead of the value while loading", () => {
    render(<MetricCard title="总销售额" value={null} loading />)
    expect(screen.getByText("总销售额")).toBeInTheDocument()
    expect(screen.getByTestId("metric-card-skeleton")).toBeInTheDocument()
    expect(screen.queryByText("暂无数据")).not.toBeInTheDocument()
  })

  it("shows an empty state when value is null and not loading", () => {
    render(<MetricCard title="总销售额" value={null} />)
    expect(screen.getByText("暂无数据")).toBeInTheDocument()
  })
})
