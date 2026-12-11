import { expect, it, vi } from "vitest"
import { isLoggedIn } from "@/hooks/useAuth"
import { Route } from "@/routes/_layout"

vi.mock("@/hooks/useAuth", () => ({ isLoggedIn: vi.fn() }))
vi.mock("@/components/Sidebar/AppSidebar", () => ({ default: () => null }))

it("任务与告警所在布局在未登录时跳转登录页", async () => {
  vi.mocked(isLoggedIn).mockReturnValue(false)
  await expect(Route.options.beforeLoad?.({} as never)).rejects.toMatchObject({
    options: { to: "/login" },
  })
  vi.mocked(isLoggedIn).mockReturnValue(true)
  await expect(Route.options.beforeLoad?.({} as never)).resolves.toBeUndefined()
})
