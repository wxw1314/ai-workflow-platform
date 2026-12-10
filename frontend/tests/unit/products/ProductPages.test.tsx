import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { AxiosError } from "axios"
import type { ReactNode } from "react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import {
  InventoryService,
  ProductsService,
  PromotionsService,
  SalesPerformanceService,
} from "@/client"
import { ProductDetail } from "@/components/Products/ProductDetail"
import { ProductList } from "@/components/Products/ProductList"

vi.mock("@tanstack/react-router", () => ({
  Link: ({ children }: { children: ReactNode }) => (
    <a href="/products">{children}</a>
  ),
}))

const product = {
  id: "product-1",
  title: "测试商品",
  sku: "SKU-1",
  platform: "taobao",
  status: "active",
  list_price: "0.00",
  currency: "CNY",
}

function renderPage(page: ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <QueryClientProvider client={client}>{page}</QueryClientProvider>,
  )
}

function responses() {
  const detail = vi.spyOn(ProductsService, "getProductEndpoint")
  const trend = vi.spyOn(
    SalesPerformanceService,
    "performanceProductTrendEndpoint",
  )
  const inventory = vi.spyOn(InventoryService, "getCurrentInventoryEndpoint")
  const promotions = vi.spyOn(
    PromotionsService,
    "listProductPromotionsEndpoint",
  )
  detail.mockResolvedValue({ data: product } as never)
  trend.mockResolvedValue({
    data: {
      points: [
        {
          business_date: "2026-11-05",
          revenue: "123.45",
          units_sold: 2,
          order_count: 1,
        },
      ],
      currency: "CNY",
    },
  } as never)
  inventory.mockResolvedValue({
    data: { status: "known", quantity_on_hand: 0 },
  } as never)
  promotions.mockResolvedValue({ data: { data: [], count: 0 } } as never)
  return { detail, trend, inventory, promotions }
}

beforeEach(() => vi.restoreAllMocks())

describe("商品页面", () => {
  it("切换筛选会取消旧请求，晚到的商品不会覆盖当前列表", async () => {
    let resolveOldRequest!: (value: unknown) => void
    const oldRequest = new Promise((resolve) => {
      resolveOldRequest = resolve
    })
    const list = vi
      .spyOn(ProductsService, "listProducts")
      .mockImplementationOnce(() => oldRequest as never)
      .mockResolvedValue({
        data: { data: [{ ...product, title: "筛选后的商品" }], count: 1 },
      } as never)
    renderPage(<ProductList ownerId="owner-1" />)
    await waitFor(() => expect(list).toHaveBeenCalledTimes(1))
    fireEvent.change(screen.getByLabelText("平台"), {
      target: { value: "taobao" },
    })
    expect(await screen.findByText("筛选后的商品")).toBeVisible()
    expect(list.mock.calls[0][0]?.signal?.aborted).toBe(true)
    await act(async () =>
      resolveOldRequest({ data: { data: [product], count: 1 } }),
    )
    expect(screen.queryByText("测试商品")).not.toBeInTheDocument()
  })

  it("按服务端分页，切换平台和状态后从第一页查询", async () => {
    const list = vi.spyOn(ProductsService, "listProducts").mockResolvedValue({
      data: { data: [product], count: 42 },
    } as never)
    renderPage(<ProductList ownerId="owner-1" />)
    expect(await screen.findByText("测试商品")).toBeVisible()
    fireEvent.click(screen.getByRole("button", { name: "下一页" }))
    await waitFor(() =>
      expect(list).toHaveBeenLastCalledWith(
        expect.objectContaining({ query: { skip: 20, limit: 20 } }),
      ),
    )
    fireEvent.change(screen.getByLabelText("平台"), {
      target: { value: "taobao" },
    })
    fireEvent.change(screen.getByLabelText("状态"), {
      target: { value: "active" },
    })
    await waitFor(() =>
      expect(list).toHaveBeenLastCalledWith(
        expect.objectContaining({
          query: { platform: "taobao", status: "active", skip: 0, limit: 20 },
        }),
      ),
    )
  })

  it("保留 API 金额精度和零库存，并校验 366 天限制", async () => {
    const { trend } = responses()
    renderPage(<ProductDetail ownerId="owner-1" productId={product.id} />)
    expect(await screen.findByText("123.45 CNY")).toBeVisible()
    expect(screen.getByText("0.00 CNY")).toBeVisible()
    expect(screen.getByText("0", { selector: "dd" })).toBeVisible()
    expect(screen.getByText("该时间范围内暂无促销")).toBeVisible()
    fireEvent.change(screen.getByLabelText("销售开始日期"), {
      target: { value: "2020-01-01" },
    })
    fireEvent.click(screen.getByRole("button", { name: "查询销售" }))
    expect(screen.getByText("日期范围最多 366 天")).toBeVisible()
    expect(trend).toHaveBeenCalledTimes(1)
    fireEvent.change(screen.getByLabelText("销售开始日期"), {
      target: { value: "2026-11-01" },
    })
    fireEvent.change(screen.getByLabelText("销售结束日期"), {
      target: { value: "2026-11-30" },
    })
    fireEvent.click(screen.getByRole("button", { name: "查询销售" }))
    await waitFor(() =>
      expect(trend).toHaveBeenLastCalledWith(
        expect.objectContaining({
          query: { date_from: "2026-11-01", date_to: "2026-11-30" },
        }),
      ),
    )
  })

  it("显示未知库存和参考库存", async () => {
    const { inventory, detail } = responses()
    detail.mockResolvedValue({
      data: { ...product, list_price: null },
    } as never)
    inventory.mockResolvedValue({
      data: { status: "unknown", last_known_quantity: 7 },
    } as never)
    renderPage(<ProductDetail ownerId="owner-1" productId={product.id} />)
    expect(await screen.findByText("7", { selector: "dd" })).toBeVisible()
    expect(
      screen.getAllByText("未知", { selector: "dd" }).length,
    ).toBeGreaterThanOrEqual(2)
  })

  it("促销查询包含结束日期并展示优惠原值与截断提示", async () => {
    const { promotions } = responses()
    promotions.mockResolvedValue({
      data: {
        data: [
          {
            id: "promo-1",
            name: "测试促销",
            status: "active",
            discount_type: "percent_off",
            discount_value: "85.00",
            starts_at: "2026-11-30T00:00:00Z",
            ends_at: null,
          },
        ],
        count: 1,
        truncated: true,
      },
    } as never)
    renderPage(<ProductDetail ownerId="owner-1" productId={product.id} />)
    expect(await screen.findByText("测试促销")).toBeVisible()
    expect(screen.getByText("支付原价比例 85.00%")).toBeVisible()
    expect(screen.getByText(/仅显示前 1 条促销/)).toBeVisible()
    fireEvent.change(screen.getByLabelText("促销开始日期"), {
      target: { value: "2026-11-30" },
    })
    fireEvent.change(screen.getByLabelText("促销结束日期"), {
      target: { value: "2026-11-30" },
    })
    fireEvent.click(screen.getByRole("button", { name: "查询促销" }))
    await waitFor(() =>
      expect(promotions).toHaveBeenLastCalledWith(
        expect.objectContaining({
          query: {
            start: "2026-11-30T00:00:00Z",
            end: "2026-12-01T00:00:00.000Z",
          },
        }),
      ),
    )
  })

  it.each([403, 404])(
    "商品请求返回 %s 时隐藏数据且不请求详情面板",
    async (status) => {
      const { detail, trend, inventory, promotions } = responses()
      detail.mockRejectedValue(
        Object.assign(new AxiosError(), { response: { status } }),
      )
      renderPage(<ProductDetail ownerId="owner-1" productId={product.id} />)
      expect(await screen.findByRole("alert")).toHaveTextContent(
        status === 403 ? "无权访问" : "商品不可用",
      )
      expect(screen.queryByText("测试商品")).not.toBeInTheDocument()
      for (const query of [trend, inventory, promotions])
        expect(query).not.toHaveBeenCalled()
    },
  )
})
