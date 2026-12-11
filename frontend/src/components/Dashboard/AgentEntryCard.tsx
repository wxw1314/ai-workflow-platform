import { BarChart3 } from "lucide-react"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"

export function AgentEntryCard() {
  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-sm text-muted-foreground">
          智能分析助手
        </CardTitle>
      </CardHeader>
      <CardContent>
        <a
          href="/analysis"
          className="flex items-center gap-2 text-sm text-primary hover:underline"
        >
          <BarChart3 className="h-4 w-4" />
          前往经营分析
        </a>
      </CardContent>
    </Card>
  )
}
