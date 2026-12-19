import { useQuery } from "@tanstack/react-query"
import { Link } from "@tanstack/react-router"
import { ArrowLeft } from "lucide-react"
import { useState } from "react"
import {
  type CurrentInventoryPublic,
  InventoryService,
  type ProductPromotionsPublic,
  type ProductPublic,
  ProductsService,
  type ProductTrend,
  PromotionsService,
  SalesPerformanceService,
} from "@/client"
import { DemoDataBadge } from "@/components/Dashboard/DemoDataBadge"
import { SalesTrendChart } from "@/components/Dashboard/SalesTrendChart"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import {
  ProductDateRange,
  recentDateRange,
  toUtcWindow,
} from "./ProductDateRange"
import {
  displayAmount,
  platformLabels,
  productAccessError,
  retryProductQuery,
  statusLabels,
} from "./productDisplay"

type ProductScope = { ownerId: string; productId: string }

export function ProductDetail({ ownerId, productId }: ProductScope) {
  const detail = useQuery({
    queryKey: ["products", ownerId, "detail", productId],
    queryFn: async ({ signal }) =>
      (
        await ProductsService.getProductEndpoint({
          path: { product_id: productId },
          signal,
          throwOnError: true,
        })
      ).data,
    retry: retryProductQuery,
    refetchOnMount: "always",
  })

  return (
    <div className="space-y-6">
      <Button variant="ghost" asChild>
        <Link to="/products">
          <ArrowLeft aria-hidden="true" />
          返回商品列表
        </Link>
      </Button>
      {detail.isError ? (
        <SectionError
          message={productAccessError(detail.error) ?? "商品详情加载失败"}
          retry={productAccessError(detail.error) ? undefined : detail.refetch}
        />
      ) : detail.isSuccess && detail.isFetchedAfterMount ? (
        <ProductOverview
          key={`${ownerId}/${productId}`}
          ownerId={ownerId}
          product={detail.data}
        />
      ) : (
        <p role="status">正在加载商品…</p>
      )}
    </div>
  )
}

function ProductOverview({
  ownerId,
  product,
}: {
  ownerId: string
  product: ProductPublic
}) {
  const [salesRange, setSalesRange] = useState(recentDateRange)
  const [promotionRange, setPromotionRange] = useState(recentDateRange)
  const scope = ["products", ownerId, "detail", product.id]
  const path = { product_id: product.id }
  const sales = useQuery({
    queryKey: [...scope, "sales", salesRange],
    queryFn: async ({ signal }) =>
      (
        await SalesPerformanceService.performanceProductTrendEndpoint({
          path,
          query: salesRange,
          signal,
          throwOnError: true,
        })
      ).data,
    retry: retryProductQuery,
  })
  const inventory = useQuery({
    queryKey: [...scope, "inventory"],
    queryFn: async ({ signal }) =>
      (
        await InventoryService.getCurrentInventoryEndpoint({
          path,
          signal,
          throwOnError: true,
        })
      ).data,
    retry: retryProductQuery,
  })
  const promotions = useQuery({
    queryKey: [...scope, "promotions", promotionRange],
    queryFn: async ({ signal }) =>
      (
        await PromotionsService.listProductPromotionsEndpoint({
          path,
          query: toUtcWindow(promotionRange),
          signal,
          throwOnError: true,
        })
      ).data,
    retry: retryProductQuery,
  })
  const accessError = [sales.error, inventory.error, promotions.error]
    .map(productAccessError)
    .find(Boolean)
  if (accessError) return <SectionError message={accessError} />

  return (
    <div className="space-y-6">
      <Card>
        <CardHeader>
          <div className="flex flex-wrap items-center gap-3">
            <h1 className="break-all text-2xl font-bold tracking-tight">
              {product.title}
            </h1>
            <DemoDataBadge isDemo={product.is_demo ?? false} />
          </div>
        </CardHeader>
        <CardContent>
          <dl className="grid grid-cols-2 gap-4 text-sm sm:grid-cols-3 lg:grid-cols-5">
            <Fact label="SKU" value={product.sku} />
            <Fact label="平台" value={platformLabels[product.platform]} />
            <Fact label="分类" value={product.category ?? "未知"} />
            <Fact label="状态" value={statusLabels[product.status]} />
            <Fact
              label="标价"
              value={displayAmount(product.list_price, product.currency)}
            />
          </dl>
        </CardContent>
      </Card>

      <section aria-labelledby="product-sales-heading" className="space-y-4">
        <div>
          <h2 id="product-sales-heading" className="text-lg font-semibold">
            销售趋势
          </h2>
          <p className="text-sm text-muted-foreground">
            按店铺业务日查询，销售额为扣除退款后的净额。
          </p>
        </div>
        <ProductDateRange
          label="销售"
          range={salesRange}
          onApply={setSalesRange}
        />
        {sales.isError ? (
          <SectionError message="销售趋势加载失败" retry={sales.refetch} />
        ) : (
          <>
            <SalesTrendChart
              trend={sales.data ?? null}
              productTitle={null}
              loading={sales.isPending}
              title="每日净销售额"
            />
            {sales.data && sales.data.points.length > 0 && (
              <SalesTable trend={sales.data} />
            )}
          </>
        )}
      </section>

      <Card>
        <CardHeader>
          <CardTitle>
            <h2>最新库存快照</h2>
          </CardTitle>
        </CardHeader>
        <CardContent>
          {inventory.isPending && <p role="status">正在加载库存…</p>}
          {inventory.isError && (
            <SectionError message="库存加载失败" retry={inventory.refetch} />
          )}
          {inventory.isSuccess && <InventoryFacts inventory={inventory.data} />}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>
            <h2>促销活动</h2>
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <p className="text-sm text-muted-foreground">
            按 UTC 日期查询，包含起止两天。
          </p>
          <ProductDateRange
            label="促销"
            range={promotionRange}
            onApply={setPromotionRange}
          />
          {promotions.isPending && <p role="status">正在加载促销…</p>}
          {promotions.isError && (
            <SectionError message="促销加载失败" retry={promotions.refetch} />
          )}
          {promotions.isSuccess && (
            <PromotionTable promotions={promotions.data} />
          )}
        </CardContent>
      </Card>
    </div>
  )
}

function Fact({ label, value }: { label: string; value: string | number }) {
  return (
    <div className="min-w-0 space-y-1">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="break-words tabular-nums">{value}</dd>
    </div>
  )
}

function SectionError({
  message,
  retry,
}: {
  message: string
  retry?: () => unknown
}) {
  return (
    <div role="alert" className="flex flex-wrap items-center gap-3">
      <p>{message}</p>
      {retry && (
        <Button variant="outline" onClick={() => retry()}>
          重试
        </Button>
      )}
    </div>
  )
}

function displayTimestamp(value: string | null | undefined) {
  return value == null
    ? "未知"
    : new Date(value).toISOString().slice(0, 19).replace("T", " ")
}

function InventoryFacts({ inventory }: { inventory: CurrentInventoryPublic }) {
  if (inventory.status === "no_data") return <p role="status">暂无库存快照</p>
  return (
    <dl className="grid grid-cols-2 gap-4 text-sm md:grid-cols-4">
      <Fact label="当前库存" value={inventory.quantity_on_hand ?? "未知"} />
      <Fact
        label="观测时间（UTC）"
        value={displayTimestamp(inventory.observed_at)}
      />
      {inventory.status === "unknown" &&
        inventory.last_known_quantity != null && (
          <>
            <Fact label="上次已知库存" value={inventory.last_known_quantity} />
            <Fact
              label="上次已知时间（UTC）"
              value={displayTimestamp(inventory.last_known_observed_at)}
            />
          </>
        )}
    </dl>
  )
}

function SalesTable({ trend }: { trend: ProductTrend }) {
  return (
    <Table aria-label="每日销售明细">
      <TableHeader>
        <TableRow>
          <TableHead scope="col">业务日</TableHead>
          <TableHead scope="col">净销售额</TableHead>
          <TableHead scope="col">净销量</TableHead>
          <TableHead scope="col">订单数</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {trend.points.map((point) => (
          <TableRow key={point.business_date}>
            <TableCell>{point.business_date}</TableCell>
            <TableCell className="tabular-nums">
              {displayAmount(point.revenue, trend.currency)}
            </TableCell>
            <TableCell className="tabular-nums">
              {point.units_sold ?? "未知"}
            </TableCell>
            <TableCell className="tabular-nums">
              {point.order_count ?? "未知"}
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  )
}

const promotionStatuses: Record<string, string> = {
  draft: "草稿",
  scheduled: "待开始",
  active: "进行中",
  ended: "已结束",
  cancelled: "已取消",
}
const discountTypes: Record<string, string> = {
  percent_off: "支付原价比例",
  amount_off: "直减",
  fixed_price: "固定价",
}

function PromotionTable({
  promotions,
}: {
  promotions: ProductPromotionsPublic
}) {
  if (promotions.data.length === 0)
    return <p role="status">该时间范围内暂无促销</p>

  return (
    <>
      {promotions.truncated && (
        <p role="status">
          仅显示前 {promotions.data.length} 条促销，可缩小日期范围。
        </p>
      )}
      {promotions.has_overlap && (
        <p className="text-sm text-muted-foreground">
          该范围内有促销时段重叠。
        </p>
      )}
      <Table aria-label="商品促销活动">
        <TableHeader>
          <TableRow>
            {["活动", "状态", "优惠", "开始时间（UTC）", "结束时间（UTC）"].map(
              (heading) => (
                <TableHead key={heading} scope="col">
                  {heading}
                </TableHead>
              ),
            )}
          </TableRow>
        </TableHeader>
        <TableBody>
          {promotions.data.map((promotion) => (
            <TableRow key={promotion.id}>
              <TableCell className="whitespace-normal">
                {promotion.name}
              </TableCell>
              <TableCell>
                {promotionStatuses[promotion.status] ?? promotion.status}
              </TableCell>
              <TableCell>
                {discountTypes[promotion.discount_type] ??
                  promotion.discount_type}{" "}
                {promotion.discount_type === "percent_off"
                  ? `${promotion.discount_value}%`
                  : displayAmount(
                      promotion.discount_value,
                      promotion.currency ?? "CNY",
                    )}
              </TableCell>
              <TableCell>{displayTimestamp(promotion.starts_at)}</TableCell>
              <TableCell>
                {promotion.ends_at == null
                  ? "无结束时间"
                  : displayTimestamp(promotion.ends_at)}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </>
  )
}
