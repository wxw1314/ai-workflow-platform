import { useQuery } from "@tanstack/react-query"
import { Link } from "@tanstack/react-router"
import { useState } from "react"
import { type Platform, type ProductStatus, ProductsService } from "@/client"
import { DemoDataBadge } from "@/components/Dashboard/DemoDataBadge"
import { Button } from "@/components/ui/button"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import {
  displayAmount,
  platformLabels,
  productAccessError,
  retryProductQuery,
  statusLabels,
} from "./productDisplay"

const PAGE_SIZE = 20

export function ProductList({ ownerId }: { ownerId: string }) {
  const [platform, setPlatform] = useState<Platform | "">("")
  const [status, setStatus] = useState<ProductStatus | "">("")
  const [page, setPage] = useState(0)
  const query = useQuery({
    queryKey: ["products", ownerId, "list", platform, status, page],
    queryFn: async ({ signal }) =>
      (
        await ProductsService.listProducts({
          query: {
            skip: page * PAGE_SIZE,
            limit: PAGE_SIZE,
            ...(platform && { platform }),
            ...(status && { status }),
          },
          signal,
          throwOnError: true,
        })
      ).data,
    retry: retryProductQuery,
  })
  const result = query.isSuccess ? query.data : undefined
  const pages = Math.max(1, Math.ceil((result?.count ?? 0) / PAGE_SIZE))

  return (
    <div className="space-y-6">
      <h1 className="text-2xl font-bold tracking-tight">商品与销售</h1>
      <div className="flex flex-wrap gap-4">
        <label className="space-y-1 text-sm">
          <span className="block">平台</span>
          <select
            className="h-9 min-w-36 rounded-md border bg-background px-3"
            value={platform}
            onChange={(event) => {
              setPlatform(event.target.value as Platform | "")
              setPage(0)
            }}
          >
            <option value="">全部平台</option>
            {Object.entries(platformLabels).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        </label>
        <label className="space-y-1 text-sm">
          <span className="block">状态</span>
          <select
            className="h-9 min-w-36 rounded-md border bg-background px-3"
            value={status}
            onChange={(event) => {
              setStatus(event.target.value as ProductStatus | "")
              setPage(0)
            }}
          >
            <option value="">全部状态</option>
            {Object.entries(statusLabels).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        </label>
      </div>
      {query.isPending && <p role="status">正在加载商品…</p>}
      {query.isError && (
        <div role="alert" className="space-x-3">
          <span>{productAccessError(query.error) ?? "商品列表加载失败"}</span>
          {!productAccessError(query.error) && (
            <Button variant="outline" onClick={() => query.refetch()}>
              重试
            </Button>
          )}
        </div>
      )}
      {result &&
        (result.data.length === 0 ? (
          <p role="status">
            {result.count === 0 ? "暂无符合条件的商品" : "本页暂无商品"}
          </p>
        ) : (
          <Table aria-label="商品列表">
            <TableHeader>
              <TableRow>
                {["商品", "SKU", "平台", "分类", "状态", "标价"].map(
                  (heading) => (
                    <TableHead key={heading} scope="col">
                      {heading}
                    </TableHead>
                  ),
                )}
              </TableRow>
            </TableHeader>
            <TableBody>
              {result.data.map((product) => (
                <TableRow key={product.id}>
                  <TableCell className="whitespace-normal font-medium">
                    <Link
                      className="underline-offset-4 hover:underline focus-visible:underline"
                      to="/products/$productId"
                      params={{ productId: product.id }}
                    >
                      {product.title}
                    </Link>
                    {product.is_demo && (
                      <span className="ml-2">
                        <DemoDataBadge isDemo />
                      </span>
                    )}
                  </TableCell>
                  <TableCell>{product.sku}</TableCell>
                  <TableCell>{platformLabels[product.platform]}</TableCell>
                  <TableCell>{product.category ?? "未知"}</TableCell>
                  <TableCell>{statusLabels[product.status]}</TableCell>
                  <TableCell className="tabular-nums">
                    {displayAmount(product.list_price, product.currency)}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        ))}
      <nav
        aria-label="商品分页"
        className="flex flex-wrap items-center justify-between gap-3"
      >
        <span className="text-sm text-muted-foreground" aria-live="polite">
          {result &&
            (page < pages
              ? `共 ${result.count} 件 · 第 ${page + 1} / ${pages} 页`
              : `共 ${result.count} 件`)}
        </span>
        <div className="flex gap-2">
          <Button
            variant="outline"
            disabled={page === 0}
            onClick={() => setPage(page - 1)}
          >
            上一页
          </Button>
          <Button
            variant="outline"
            disabled={!result || page + 1 >= pages}
            onClick={() => setPage(page + 1)}
          >
            下一页
          </Button>
        </div>
      </nav>
    </div>
  )
}
