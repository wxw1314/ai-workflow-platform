import type { AlertPublic, AlertSeverity } from "@/client"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Skeleton } from "@/components/ui/skeleton"

interface AlertSummaryCardProps {
  alerts: AlertPublic[]
  loading: boolean
  error: string | null
}

const SEVERITY_LABELS: Record<AlertSeverity, string> = {
  critical: "严重",
  warning: "警告",
  info: "提示",
}

const SEVERITY_ORDER: AlertSeverity[] = ["critical", "warning", "info"]

export function AlertSummaryCard({
  alerts,
  loading,
  error,
}: AlertSummaryCardProps) {
  const countsBySeverity = alerts.reduce(
    (acc, alert) => {
      acc[alert.severity] = (acc[alert.severity] ?? 0) + 1
      return acc
    },
    {} as Record<AlertSeverity, number>,
  )

  const recentAlerts = [...alerts]
    .sort((a, b) => b.last_seen_at.localeCompare(a.last_seen_at))
    .slice(0, 5)

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-sm text-muted-foreground">
          告警概览
        </CardTitle>
      </CardHeader>
      <CardContent>
        {loading ? (
          <Skeleton
            data-testid="alert-summary-skeleton"
            className="h-32 w-full"
          />
        ) : error ? (
          <p className="text-sm text-destructive">{error}</p>
        ) : alerts.length === 0 ? (
          <p className="text-sm text-muted-foreground">暂无告警</p>
        ) : (
          <div className="space-y-4">
            <div className="flex gap-4">
              {SEVERITY_ORDER.filter(
                (severity) => countsBySeverity[severity],
              ).map((severity) => (
                <div key={severity} className="flex items-baseline gap-1">
                  <span className="text-sm text-muted-foreground">
                    {SEVERITY_LABELS[severity]}
                  </span>
                  <span className="text-lg font-semibold">
                    {countsBySeverity[severity]}
                  </span>
                </div>
              ))}
            </div>
            <ul className="space-y-1">
              {recentAlerts.map((alert) => (
                <li
                  key={alert.id}
                  className="flex items-center justify-between text-sm"
                >
                  <span>{alert.rule_key}</span>
                  <span className="text-muted-foreground">
                    {SEVERITY_LABELS[alert.severity]}
                  </span>
                </li>
              ))}
            </ul>
          </div>
        )}
      </CardContent>
    </Card>
  )
}
