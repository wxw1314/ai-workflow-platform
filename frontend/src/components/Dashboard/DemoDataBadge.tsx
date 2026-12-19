import { Badge } from "@/components/ui/badge"

interface DemoDataBadgeProps {
  isDemo: boolean
}

export function DemoDataBadge({ isDemo }: DemoDataBadgeProps) {
  if (!isDemo) {
    return null
  }

  return <Badge variant="secondary">演示数据</Badge>
}
