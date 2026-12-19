import type { ProductRankItem } from "@/client"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Skeleton } from "@/components/ui/skeleton"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"

interface ProductPerformanceTableProps {
  items: ProductRankItem[]
  loading: boolean
  error: string | null
}

export function ProductPerformanceTable({
  items,
  loading,
  error,
}: ProductPerformanceTableProps) {
  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-sm text-muted-foreground">
          商品表现 Top 5
        </CardTitle>
      </CardHeader>
      <CardContent>
        {loading ? (
          <Skeleton
            data-testid="product-performance-skeleton"
            className="h-40 w-full"
          />
        ) : error ? (
          <p className="text-sm text-destructive">{error}</p>
        ) : items.length === 0 ? (
          <p className="text-sm text-muted-foreground">暂无商品销售数据</p>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>商品</TableHead>
                <TableHead>SKU</TableHead>
                <TableHead>销售额</TableHead>
                <TableHead>销量</TableHead>
                <TableHead>订单数</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {items.map((item) => (
                <TableRow key={item.product_id}>
                  <TableCell>{item.title}</TableCell>
                  <TableCell>{item.sku}</TableCell>
                  <TableCell>
                    {item.currency} {item.total_revenue}
                  </TableCell>
                  <TableCell>{item.total_units_sold}</TableCell>
                  <TableCell>{item.order_count}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </CardContent>
    </Card>
  )
}
