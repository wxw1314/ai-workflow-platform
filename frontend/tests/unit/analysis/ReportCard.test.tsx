import { fireEvent, render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { ReportCard } from "@/components/Analysis/ReportCard"

describe("结构化报告", () => {
  it("按文本显示不可信内容，只在指标卡使用证据值，并可展开来源", () => {
    const content = '<img src="fixture.png"> [链接](javascript:fixture)'
    const { container } = render(
      <ReportCard
        report={{
          query: "竞品分析",
          status: "partial",
          conclusion: content,
          metrics: [
            {
              name: "competitor_price",
              label: null,
              value: "999",
              unit: "money",
              currency: "CNY",
              evidence_id: "p",
            },
            {
              name: "unsupported",
              label: "未验证指标",
              value: "888",
              unit: "units",
              currency: null,
            },
          ],
          sections: [
            { kind: "limitation", text: "只有单条快照", evidence_ids: ["p"] },
          ],
          evidence_bundle: {
            items: [
              {
                id: "p",
                metric: "competitor_price",
                subject_id: "competitor-id",
                definition: "观测价格",
                value: "39.00",
                unit: "money",
                currency: "CNY",
                period: null,
                source: {
                  kind: "competitor_snapshot",
                  snapshot_id: "price-snapshot-id",
                },
                collected_at: "2026-12-08T08:30:00Z",
                status: "available",
                limitations: [],
              },
            ],
            limitations: [],
          },
        }}
      />,
    )
    expect(screen.getByText(content)).toBeVisible()
    expect(container.querySelector("img, a")).toBeNull()
    expect(screen.queryByText(/999|888|未验证指标/)).not.toBeInTheDocument()
    expect(screen.getAllByText("39.00 CNY")[0]).toBeVisible()
    const source = screen.getByText(/竞品价格快照/)
    fireEvent.click(source)
    expect(source.closest("details")).toHaveAttribute("open")
    expect(screen.getByText("price-snapshot-id")).toBeVisible()
  })
})
