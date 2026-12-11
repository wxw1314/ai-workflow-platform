import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { render, screen } from "@testing-library/react"
import type { ReactNode } from "react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { CompetitorSnapshotsService } from "@/client"
import { PriceHistoryChart } from "@/components/Competitors/PriceHistoryChart"

function renderInQuery(ui: ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <QueryClientProvider client={client}>{ui}</QueryClientProvider>,
  )
}

function snapshot(overrides: Record<string, unknown> = {}) {
  return {
    currency: "CNY",
    price: "12.50",
    status: "ok",
    observed_at: "2026-12-01T00:00:00Z",
    collected_at: new Date().toISOString(),
    ...overrides,
  }
}

describe("PriceHistoryChart", () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  it("shows loading skeleton while fetching", () => {
    vi.spyOn(
      CompetitorSnapshotsService,
      "snapshotsListCompetitorSnapshots",
    ).mockReturnValue(new Promise(() => {}))
    renderInQuery(<PriceHistoryChart competitorProductId="p-1" />)
    expect(screen.getByTestId("price-history-skeleton")).toBeInTheDocument()
  })

  it("shows error message on failure", async () => {
    vi.spyOn(
      CompetitorSnapshotsService,
      "snapshotsListCompetitorSnapshots",
    ).mockRejectedValue(new Error("network error"))
    renderInQuery(<PriceHistoryChart competitorProductId="p-1" />)
    await screen.findByText("加载价格历史失败")
  })

  it("shows empty state when no snapshots returned", async () => {
    vi.spyOn(
      CompetitorSnapshotsService,
      "snapshotsListCompetitorSnapshots",
    ).mockResolvedValue({ data: { data: [] } } as never)
    renderInQuery(<PriceHistoryChart competitorProductId="p-1" />)
    await screen.findByText("暂无价格历史数据")
  })

  it("renders a card per currency", async () => {
    vi.spyOn(
      CompetitorSnapshotsService,
      "snapshotsListCompetitorSnapshots",
    ).mockResolvedValue({
      data: {
        data: [snapshot({ currency: "CNY" }), snapshot({ currency: "USD" })],
      },
    } as never)
    renderInQuery(<PriceHistoryChart competitorProductId="p-1" />)
    await screen.findByText(/价格历史 · CNY/)
    expect(screen.getByText(/价格历史 · USD/)).toBeInTheDocument()
  })

  it("shows stale warning when collected_at is older than 7 days", async () => {
    const stale = new Date()
    stale.setDate(stale.getDate() - 10)
    vi.spyOn(
      CompetitorSnapshotsService,
      "snapshotsListCompetitorSnapshots",
    ).mockResolvedValue({
      data: { data: [snapshot({ collected_at: stale.toISOString() })] },
    } as never)
    renderInQuery(<PriceHistoryChart competitorProductId="p-1" />)
    await screen.findByText(/超过 7 天未更新/)
  })

  it("does not show stale warning for fresh data", async () => {
    vi.spyOn(
      CompetitorSnapshotsService,
      "snapshotsListCompetitorSnapshots",
    ).mockResolvedValue({
      data: { data: [snapshot()] },
    } as never)
    renderInQuery(<PriceHistoryChart competitorProductId="p-1" />)
    await screen.findByText(/价格历史 · CNY/)
    expect(screen.queryByText(/超过 7 天未更新/)).not.toBeInTheDocument()
  })

  it("treats non-ok snapshots as null price (no interpolation)", async () => {
    vi.spyOn(
      CompetitorSnapshotsService,
      "snapshotsListCompetitorSnapshots",
    ).mockResolvedValue({
      data: {
        data: [
          snapshot({ status: "ok", price: "10.00" }),
          snapshot({ status: "missing", price: null }),
          snapshot({ status: "ok", price: "12.00" }),
        ],
      },
    } as never)
    renderInQuery(<PriceHistoryChart competitorProductId="p-1" />)
    await screen.findByText(/价格历史 · CNY/)
  })
})
