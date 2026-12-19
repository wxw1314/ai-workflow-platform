import {
  Activity,
  BarChart3,
  Bell,
  BookOpen,
  ClipboardCheck,
  Home,
  Package,
  Tags,
  Target,
  Users,
} from "lucide-react"

import { SidebarAppearance } from "@/components/Common/Appearance"
import { Logo } from "@/components/Common/Logo"
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarHeader,
} from "@/components/ui/sidebar"
import useAuth from "@/hooks/useAuth"
import { type Item, Main } from "./Main"
import { User } from "./User"

const baseItems: Item[] = [
  { icon: Home, title: "首页", path: "/" },
  { icon: Package, title: "商品与销售", path: "/products" },
  { icon: BookOpen, title: "经营知识库", path: "/knowledge-bases" },
  { icon: BarChart3, title: "经营分析", path: "/analysis" },
  { icon: Target, title: "竞品监控", path: "/competitors" },
  { icon: Tags, title: "定价方案", path: "/pricing" },
  { icon: ClipboardCheck, title: "审批中心", path: "/approvals" },
  { icon: Activity, title: "监控任务", path: "/monitoring-tasks" },
  { icon: Bell, title: "告警中心", path: "/alerts" },
]

export function AppSidebar() {
  const { user: currentUser } = useAuth()

  const items = currentUser?.is_superuser
    ? [...baseItems, { icon: Users, title: "用户中心", path: "/admin" }]
    : baseItems

  return (
    <Sidebar collapsible="icon">
      <SidebarHeader className="px-4 py-6 group-data-[collapsible=icon]:px-0 group-data-[collapsible=icon]:items-center">
        <Logo variant="responsive" />
      </SidebarHeader>
      <SidebarContent>
        <Main items={items} />
      </SidebarContent>
      <SidebarFooter>
        <SidebarAppearance />
        <User user={currentUser} />
      </SidebarFooter>
    </Sidebar>
  )
}

export default AppSidebar
