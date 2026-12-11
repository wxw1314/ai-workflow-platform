import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { fireEvent, render, screen } from "@testing-library/react"
import type { ComponentType, ReactNode } from "react"
import { afterEach, expect, it, vi } from "vitest"
import { PricingService, ProductsService } from "@/client"
import { Route } from "@/routes/_layout/pricing"

vi.mock("@/hooks/useAuth", () => ({
  default: () => ({ user: { id: "pricing-owner" } }),
}))
vi.mock("@tanstack/react-router", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@tanstack/react-router")>()),
  Link: ({ children }: { children: ReactNode }) => (
    <a href="/approvals">{children}</a>
  ),
}))

afterEach(() => vi.restoreAllMocks())

it("发送精确的候选售价并显示毛利底线、假设与风险", async () => {
  vi.spyOn(ProductsService, "listProducts").mockResolvedValue({
    data: { count: 1, data: [{ id: "sku-1", sku: "T-1", title: "测试商品" }] },
  } as never)
  const preview = vi
    .spyOn(PricingService, "previewPricingEndpoint")
    .mockResolvedValue({
      data: {
        currency: "CNY",
        current_price: "99.00",
        min_margin_rate_applied: "0.15",
        min_margin_rule_source: "人工输入",
        scenarios: [
          {
            candidate_price: "100.00",
            status: "infeasible",
            reason: "below_min_margin",
            gross_margin_rate: "0.12",
            assumptions: ["每单固定运费"],
          },
          {
            candidate_price: "120.20",
            status: "computed",
            gross_margin_rate: "0.2667",
          },
        ],
      },
    } as never)
  const Page = Route.options.component as ComponentType
  render(
    <QueryClientProvider client={new QueryClient()}>
      <Page />
    </QueryClientProvider>,
  )
  await screen.findByRole("option", { name: "T-1 · 测试商品" })
  fireEvent.change(screen.getByLabelText("商品"), {
    target: { value: "sku-1" },
  })
  fireEvent.change(screen.getByLabelText("候选售价"), {
    target: { value: "100.00，120.20" },
  })
  fireEvent.change(screen.getByLabelText("最低毛利率（%，可选）"), {
    target: { value: "15" },
  })
  fireEvent.click(screen.getByRole("button", { name: "试算" }))

  expect(await screen.findByText("低于毛利底线")).toBeVisible()
  expect(screen.getByText("CNY 120.20")).toBeVisible()
  expect(screen.getByText("15% · 人工输入")).toBeVisible()
  expect(screen.getByText("每单固定运费")).toBeVisible()
  expect(preview).toHaveBeenCalledWith({
    path: { product_id: "sku-1" },
    body: { candidate_prices: ["100.00", "120.20"], min_margin_percent: "15" },
  })
})
