import { createFileRoute } from "@tanstack/react-router"
import { MonitoringTasks } from "@/components/Monitoring/MonitoringTasks"
import useAuth from "@/hooks/useAuth"

export const Route = createFileRoute("/_layout/monitoring-tasks")({
  component: Page,
  head: () => ({ meta: [{ title: "监控任务" }] }),
})

function Page() {
  const { user } = useAuth()
  return user ? (
    <MonitoringTasks key={user.id} accountId={user.id} />
  ) : (
    <p role="status">正在加载账户…</p>
  )
}
