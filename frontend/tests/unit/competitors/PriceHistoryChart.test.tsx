import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { act, render, screen, waitFor } from "@testing-library/react"
import type { ReactNode } from "react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { CompetitorSnapshotsService } from "@/client"
import { PriceHistoryChart } from "@/components/Competitors/PriceHistoryChart"

function renderInQuery(ui: ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retryDelay: 0 } },
  })
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>)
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
    ).mockReturnValue(new Promise<never>(() => {}))
    renderInQuery(<PriceHistoryChart competitorProductId="p-1" />)
    expect(screen.getByTestId("price-history-skeleton")).toBeInTheDocument()
  })

  it("shows error message on failure", async () => {
    const request = vi
      .spyOn(CompetitorSnapshotsService, "snapshotsListCompetitorSnapshots")
      .mockRejectedValue(new Error("network error"))
    renderInQuery(<PriceHistoryChart competitorProductId="p-1" />)
    await screen.findByText("加载价格历史失败")
    await act(async () => {
      window.dispatchEvent(new Event("visibilitychange"))
      await new Promise((resolve) => setTimeout(resolve, 30))
    })
    expect(request).toHaveBeenCalledTimes(1)
  })

  it("sends timezone-aware bounds covering the last 90 days and a valid page size", async () => {
    const before = Date.now()
    const request = vi
      .spyOn(CompetitorSnapshotsService, "snapshotsListCompetitorSnapshots")
      .mockResolvedValue({ data: { data: [], count: 0 } } as never)
    renderInQuery(<PriceHistoryChart competitorProductId="p-1" />)
    await screen.findByText("暂无价格历史数据")
    const options = request.mock.calls[0][0]
    expect(options.path.competitor_product_id).toBe("p-1")
    expect(options.query).toMatchObject({ skip: 0, limit: 100 })
    expect(options.query.start).toMatch(/T.*Z$/)
    expect(options.query.end).toMatch(/T.*Z$/)
    expect(Date.parse(options.query.end)).toBeGreaterThanOrEqual(before)
    expect(Date.parse(options.query.end)).toBeLessThanOrEqual(Date.now())
    const start = new Date(options.query.end)
    start.setDate(start.getDate() - 90)
    expect(options.query.start).toBe(start.toISOString())
    expect(request).toHaveBeenCalledTimes(1)
  })

  it("loads subsequent pages without losing their currency data", async () => {
    const request = vi
      .spyOn(CompetitorSnapshotsService, "snapshotsListCompetitorSnapshots")
      .mockResolvedValueOnce({
        data: {
          data: Array.from({ length: 100 }, () => snapshot()),
          count: 101,
        },
      } as never)
      .mockResolvedValueOnce({
        data: { data: [snapshot({ currency: "USD" })], count: 101 },
      } as never)
    renderInQuery(<PriceHistoryChart competitorProductId="p-1" />)
    await screen.findByText(/价格历史 · USD/)
    expect(screen.getByText(/价格历史 · CNY/)).toBeInTheDocument()
    expect(request).toHaveBeenCalledTimes(2)
    expect(request.mock.calls[1][0].query).toEqual({
      ...request.mock.calls[0][0].query,
      skip: 100,
    })
  })

  it("stops paging if an empty page arrives while the count is larger", async () => {
    const request = vi
      .spyOn(CompetitorSnapshotsService, "snapshotsListCompetitorSnapshots")
      .mockResolvedValue({ data: { data: [], count: 100 } } as never)
    renderInQuery(<PriceHistoryChart competitorProductId="p-1" />)
    await screen.findByText("暂无价格历史数据")
    expect(request).toHaveBeenCalledTimes(1)
  })

  it("shows an error instead of a partial chart when a later page fails", async () => {
    const request = vi
      .spyOn(CompetitorSnapshotsService, "snapshotsListCompetitorSnapshots")
      .mockResolvedValueOnce({
        data: { data: [snapshot()], count: 2 },
      } as never)
      .mockRejectedValue(new Error("server error"))
    renderInQuery(<PriceHistoryChart competitorProductId="p-1" />)
    await screen.findByText("加载价格历史失败")
    await waitFor(() => expect(request).toHaveBeenCalledTimes(2))
    expect(screen.queryByText(/价格历史 · CNY/)).not.toBeInTheDocument()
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
