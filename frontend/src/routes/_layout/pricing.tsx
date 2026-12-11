import { useMutation, useQuery } from "@tanstack/react-query"
import { createFileRoute, Link } from "@tanstack/react-router"
import { type FormEvent, useState } from "react"
import { type PricingPreview, PricingService, ProductsService } from "@/client"
import { formatUtc } from "@/components/Approvals/display"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import useAuth from "@/hooks/useAuth"

export const Route = createFileRoute("/_layout/pricing")({
  component: PricingPage,
  head: () => ({ meta: [{ title: "定价方案" }] }),
})

const pageSize = 20
const pricePattern = /^\d{1,10}(?:\.\d{1,2})?$/
const floorPattern = /^\d{1,3}(?:\.\d{1,4})?$/
const scenarioStatus = {
  computed: "可计算",
  infeasible: "低于毛利底线",
  not_computable: "数据不足或口径不符",
}

const scenarioReasons: Record<string, string> = {
  missing_cost: "当前没有生效的成本版本。",
  currency_mismatch: "成本币种与销售币种不一致，缺少换算规则。",
  fee_currency_mismatch: "固定费用与销售币种不一致，缺少换算规则。",
  below_min_margin: "该售价对应的毛利率低于输入的底线。",
}

function PricingPage() {
  const { user } = useAuth()
  return user ? (
    <PricingComparison key={user.id} accountId={user.id} />
  ) : (
    <p role="status">正在加载账户…</p>
  )
}

function PricingComparison({ accountId }: { accountId: string }) {
  const [page, setPage] = useState(0)
  const [productId, setProductId] = useState("")
  const [candidates, setCandidates] = useState("")
  const [floor, setFloor] = useState("")
  const [validation, setValidation] = useState("")
  const products = useQuery({
    queryKey: ["pricing-products", accountId, page],
    queryFn: async ({ signal }) =>
      (
        await ProductsService.listProducts({
          query: { limit: pageSize, skip: page * pageSize },
          signal,
        })
      ).data,
    retry: false,
  })
  const preview = useMutation({
    mutationFn: async ({
      prices,
      margin,
    }: {
      prices: string[]
      margin: string
    }) =>
      (
        await PricingService.previewPricingEndpoint({
          path: { product_id: productId },
          body: {
            candidate_prices: prices,
            min_margin_percent: margin || null,
          },
        })
      ).data,
    retry: false,
  })

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (preview.isPending) return
    const prices = candidates
      .trim()
      .split(/[\s,，、]+/)
      .filter(Boolean)
    const margin = floor.trim()
    if (
      !productId ||
      prices.length < 1 ||
      prices.length > 10 ||
      prices.some((price) => !pricePattern.test(price) || Number(price) <= 0)
    ) {
      setValidation(
        "请选择商品，并输入 1 至 10 个大于零、最多两位小数的候选售价。",
      )
      return
    }
    if (margin && (!floorPattern.test(margin) || Number(margin) > 100)) {
      setValidation("毛利底线须为 0 至 100 之间的百分数，最多四位小数。")
      return
    }
    setValidation("")
    // 金额与毛利底线按文本传给 API，由 Decimal 计算并判定是否低于底线。
    preview.mutate({ prices, margin })
  }

  function resetPreview() {
    preview.reset()
    setValidation("")
  }

  function browse(nextPage: number) {
    setPage(nextPage)
    setProductId("")
    resetPreview()
  }

  return (
    <div className="space-y-5">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-semibold">定价方案</h1>
        <Button asChild variant="outline">
          <Link to="/approvals">审批中心</Link>
        </Button>
      </header>
      <Card>
        <CardHeader>
          <CardTitle>比较候选售价</CardTitle>
        </CardHeader>
        <CardContent>
          <form className="space-y-4" onSubmit={submit}>
            <div className="space-y-2">
              <Label htmlFor="pricing-product">商品</Label>
              <div className="flex flex-wrap items-center gap-2">
                <select
                  id="pricing-product"
                  className="min-w-0 max-w-full rounded-md border bg-background p-2 text-sm"
                  disabled={preview.isPending || !products.isSuccess}
                  value={productId}
                  onChange={(event) => {
                    setProductId(event.target.value)
                    resetPreview()
                  }}
                >
                  <option value="">请选择商品</option>
                  {products.data?.data.map((product) => (
                    <option key={product.id} value={product.id}>
                      {product.sku} · {product.title}
                    </option>
                  ))}
                </select>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={page === 0 || preview.isPending}
                  onClick={() => browse(page - 1)}
                >
                  上一页
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={
                    preview.isPending ||
                    (page + 1) * pageSize >= (products.data?.count ?? 0)
                  }
                  onClick={() => browse(page + 1)}
                >
                  下一页
                </Button>
              </div>
              {products.isPending && <p role="status">正在加载商品…</p>}
              {products.isError && (
                <p role="alert">
                  商品加载失败。{" "}
                  <Button
                    type="button"
                    variant="link"
                    onClick={() => void products.refetch()}
                  >
                    重试
                  </Button>
                </p>
              )}
              {products.isSuccess && products.data.count === 0 && (
                <p>暂无可试算的商品。</p>
              )}
            </div>
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="space-y-2">
                <Label htmlFor="pricing-candidates">候选售价</Label>
                <Input
                  id="pricing-candidates"
                  type="text"
                  placeholder="例如 89.90, 99.90, 109.90"
                  maxLength={160}
                  disabled={preview.isPending}
                  value={candidates}
                  onChange={(event) => {
                    setCandidates(event.target.value)
                    resetPreview()
                  }}
                />
              </div>
              <div className="space-y-2">
                <Label htmlFor="pricing-floor">最低毛利率（%，可选）</Label>
                <Input
                  id="pricing-floor"
                  type="text"
                  inputMode="decimal"
                  placeholder="例如 15"
                  maxLength={8}
                  disabled={preview.isPending}
                  value={floor}
                  onChange={(event) => {
                    setFloor(event.target.value)
                    resetPreview()
                  }}
                />
              </div>
            </div>
            {validation && <p role="alert">{validation}</p>}
            {preview.isError && (
              <p role="alert">试算失败，请核对商品和价格后重试。</p>
            )}
            <Button disabled={preview.isPending || !productId} type="submit">
              {preview.isPending ? "正在试算…" : "试算"}
            </Button>
          </form>
        </CardContent>
      </Card>
      {preview.data && <Comparison result={preview.data} />}
    </div>
  )
}

const percent = (rate: string | null | undefined) =>
  rate == null
    ? "未记录"
    : `${(Number(rate) * 100).toLocaleString("zh-CN", { maximumFractionDigits: 4 })}%`

function Comparison({ result }: { result: PricingPreview }) {
  const money = (amount: string | null | undefined) =>
    amount == null ? "未记录" : `${result.currency} ${amount}`
  const notes = Array.from(
    new Set([...(result.fee_caliber ?? []), ...(result.limitations ?? [])]),
  )
  return (
    <Card>
      <CardHeader>
        <CardTitle>方案比较</CardTitle>
      </CardHeader>
      <CardContent className="space-y-4">
        <dl className="grid gap-3 text-sm sm:grid-cols-3">
          {[
            ["当前标价", money(result.current_price)],
            ["单位成本", money(result.unit_cost)],
            [
              "最低毛利率",
              result.min_margin_rate_applied == null
                ? "未设置"
                : `${percent(result.min_margin_rate_applied)} · ${result.min_margin_rule_source}`,
            ],
            ["商品更新时间", formatUtc(result.product_updated_at)],
            ["成本版本生效时间", formatUtc(result.cost_effective_from)],
            ["试算时间", formatUtc(result.calculated_at)],
          ].map(([name, value]) => (
            <div key={name}>
              <dt className="text-muted-foreground">{name}</dt>
              <dd>{value}</dd>
            </div>
          ))}
        </dl>
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>候选售价</TableHead>
              <TableHead>费用</TableHead>
              <TableHead>毛利</TableHead>
              <TableHead>毛利率</TableHead>
              <TableHead>判定</TableHead>
              <TableHead>假设与风险</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {result.scenarios.map((scenario, index) => (
              <TableRow key={`${scenario.candidate_price}-${index}`}>
                <TableCell>{money(scenario.candidate_price)}</TableCell>
                <TableCell>{money(scenario.total_fees)}</TableCell>
                <TableCell>{money(scenario.gross_profit)}</TableCell>
                <TableCell>{percent(scenario.gross_margin_rate)}</TableCell>
                <TableCell>
                  <Badge
                    variant={
                      scenario.status === "infeasible"
                        ? "destructive"
                        : "secondary"
                    }
                  >
                    {scenarioStatus[scenario.status]}
                  </Badge>
                </TableCell>
                <TableCell className="min-w-52 whitespace-normal">
                  {scenario.reason && scenarioReasons[scenario.reason] && (
                    <p>{scenarioReasons[scenario.reason]}</p>
                  )}
                  {[
                    ...(scenario.assumptions ?? []),
                    ...(scenario.limitations ?? []),
                  ].map((note, noteIndex) => (
                    <p key={`${noteIndex}-${note}`}>{note}</p>
                  ))}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
        {notes.length > 0 && (
          <section>
            <h3 className="font-medium">计算口径与数据限制</h3>
            <ul className="list-disc pl-5 text-sm text-muted-foreground">
              {notes.map((note) => (
                <li key={note}>{note}</li>
              ))}
            </ul>
          </section>
        )}
      </CardContent>
    </Card>
  )
}
