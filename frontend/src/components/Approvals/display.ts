import type { ApprovalStatus } from "@/client"

export const approvalStatus: Record<ApprovalStatus, string> = {
  pending: "待审批",
  approved: "已批准",
  rejected: "已拒绝",
  expired: "已过期",
  executing: "执行中",
  succeeded: "执行成功",
  failed: "执行失败",
}

export function formatUtc(value: string | null | undefined) {
  if (!value) return "未记录"
  // 旧接口返回的无时区时间戳在数据库中也按 UTC 存储。
  const date = new Date(
    /(?:Z|[+-]\d{2}:\d{2})$/i.test(value) ? value : `${value}Z`,
  )
  if (Number.isNaN(date.valueOf())) return "无法识别"
  return `${date.toISOString().slice(0, 19).replace("T", " ")} UTC`
}
