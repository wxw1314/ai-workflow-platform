import { isAxiosError } from "axios"
import type { Platform, ProductStatus } from "@/client"

export const platformLabels: Record<Platform, string> = {
  taobao: "淘宝",
  tmall: "天猫",
  jd: "京东",
  pdd: "拼多多",
  douyin: "抖音",
  xiaohongshu: "小红书",
  shopify: "Shopify",
  other: "其他",
}

export const statusLabels: Record<ProductStatus, string> = {
  active: "在售",
  inactive: "停用",
  archived: "已归档",
}

export function displayAmount(amount: string | null, currency: string) {
  return amount == null ? "未知" : `${amount} ${currency}`
}

export function productAccessError(error: unknown) {
  const status = isAxiosError(error) ? error.response?.status : undefined
  if (status === 401 || status === 403) return "无权访问"
  if (status === 404) return "商品不可用"
  return undefined
}

export function retryProductQuery(failureCount: number, error: Error) {
  const status = isAxiosError(error) ? error.response?.status : undefined
  return failureCount < 2 && (status == null || status >= 500)
}
