import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Skeleton } from "@/components/ui/skeleton"

interface MetricCardProps {
  title: string
  value: string | null
  unit?: string
  loading?: boolean
}

export function MetricCard({ title, value, unit, loading }: MetricCardProps) {
  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-sm text-muted-foreground">{title}</CardTitle>
      </CardHeader>
      <CardContent>
        {loading ? (
          <Skeleton data-testid="metric-card-skeleton" className="h-8 w-24" />
        ) : value === null ? (
          <p className="text-sm text-muted-foreground">暂无数据</p>
        ) : (
          <p className="text-2xl font-semibold">
            {value}
            {unit && (
              <span className="ml-1 text-sm text-muted-foreground">{unit}</span>
            )}
          </p>
        )}
      </CardContent>
    </Card>
  )
}
