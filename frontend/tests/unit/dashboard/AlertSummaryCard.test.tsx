import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import type { AlertPublic } from "@/client"
import { AlertSummaryCard } from "@/components/Dashboard/AlertSummaryCard"

const alerts: AlertPublic[] = [
  {
    id: "a1",
    owner_id: "u1",
    task_id: "t1",
    rule_key: "price_drop",
    severity: "critical",
    status: "open",
    evidence: null,
    occurrence_count: 3,
    last_seen_at: "2026-12-10T08:00:00Z",
    acknowledged_at: null,
    resolved_at: null,
    created_at: "2026-12-09T08:00:00Z",
  },
  {
    id: "a2",
    owner_id: "u1",
    task_id: "t2",
    rule_key: "stock_low",
    severity: "warning",
    status: "open",
    evidence: null,
    occurrence_count: 1,
    last_seen_at: "2026-12-10T07:00:00Z",
    acknowledged_at: null,
    resolved_at: null,
    created_at: "2026-12-10T07:00:00Z",
  },
  {
    id: "a3",
    owner_id: "u1",
    task_id: "t3",
    rule_key: "stock_low",
    severity: "warning",
    status: "open",
    evidence: null,
    occurrence_count: 1,
    last_seen_at: "2026-12-10T06:00:00Z",
    acknowledged_at: null,
    resolved_at: null,
    created_at: "2026-12-10T06:00:00Z",
  },
]

describe("AlertSummaryCard", () => {
  it("shows a count per severity", () => {
    render(<AlertSummaryCard alerts={alerts} loading={false} error={null} />)
    expect(screen.getAllByText("严重").length).toBeGreaterThan(0)
    expect(screen.getAllByText("警告").length).toBeGreaterThan(0)
    expect(screen.getByText("1")).toBeInTheDocument()
    expect(screen.getByText("2")).toBeInTheDocument()
  })

  it("lists recent alerts by rule key", () => {
    render(<AlertSummaryCard alerts={alerts} loading={false} error={null} />)
    expect(screen.getByText("price_drop")).toBeInTheDocument()
    expect(screen.getAllByText("stock_low").length).toBeGreaterThan(0)
  })

  it("shows a loading skeleton while loading", () => {
    render(<AlertSummaryCard alerts={[]} loading error={null} />)
    expect(screen.getByTestId("alert-summary-skeleton")).toBeInTheDocument()
  })

  it("shows an empty state when there are no open alerts", () => {
    render(<AlertSummaryCard alerts={[]} loading={false} error={null} />)
    expect(screen.getByText("暂无告警")).toBeInTheDocument()
  })

  it("shows an error state when the request failed", () => {
    render(<AlertSummaryCard alerts={[]} loading={false} error="加载失败" />)
    expect(screen.getByText("加载失败")).toBeInTheDocument()
    expect(screen.queryByText("暂无告警")).not.toBeInTheDocument()
  })
})
