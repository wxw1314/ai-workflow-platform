import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts"
import type { ProductTrend } from "@/client"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Skeleton } from "@/components/ui/skeleton"

interface SalesTrendChartProps {
  trend: ProductTrend | null
  productTitle: string | null
  loading: boolean
}

export function SalesTrendChart({
  trend,
  productTitle,
  loading,
}: SalesTrendChartProps) {
  const points = trend?.points ?? []

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-sm text-muted-foreground">
          {productTitle ? (
            <>销售额最高商品趋势 · {productTitle}</>
          ) : (
            "销售额最高商品趋势"
          )}
        </CardTitle>
      </CardHeader>
      <CardContent>
        {loading ? (
          <Skeleton
            data-testid="sales-trend-skeleton"
            className="h-56 w-full"
          />
        ) : points.length === 0 ? (
          <p className="text-sm text-muted-foreground">暂无销售趋势数据</p>
        ) : (
          <ResponsiveContainer width="100%" height={224}>
            <LineChart data={points}>
              <CartesianGrid strokeDasharray="3 3" />
              <XAxis dataKey="business_date" tick={{ fontSize: 12 }} />
              <YAxis tick={{ fontSize: 12 }} />
              <Tooltip />
              <Line
                type="monotone"
                dataKey="revenue"
                stroke="#2563eb"
                dot={false}
              />
            </LineChart>
          </ResponsiveContainer>
        )}
      </CardContent>
    </Card>
  )
}
