import { createFileRoute } from "@tanstack/react-router"
import { Alerts } from "@/components/Monitoring/Alerts"
import useAuth from "@/hooks/useAuth"

export const Route = createFileRoute("/_layout/alerts")({
  component: Page,
  head: () => ({ meta: [{ title: "告警中心" }] }),
})

function Page() {
  const { user } = useAuth()
  return user ? (
    <Alerts key={user.id} accountId={user.id} />
  ) : (
    <p role="status">正在加载账户…</p>
  )
}
