import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { act, fireEvent, render, screen } from "@testing-library/react"
import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { ApprovalsService } from "@/client"
import { ApprovalDetail } from "@/components/Approvals/ApprovalDetail"

const detail = {
  id: "request-1",
  requester_id: "requester-1",
  target_id: "product-1",
  target_type: "product",
  action_type: "price_adjust",
  status: "pending",
  can_review: true,
  can_execute: false,
  deadline_passed: false,
  payload: { before: { price: "99.00" }, after: { price: "120.00" } },
  created_at: "2026-12-01T00:00:00Z",
  expires_at: "2026-12-12T00:00:00Z",
}

function show() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  render(
    <QueryClientProvider client={client}>
      <ApprovalDetail requestId={detail.id} accountId="viewer-1" />
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  vi.spyOn(ApprovalsService, "getApprovalRequestEndpoint").mockResolvedValue({
    data: detail,
  } as never)
  vi.spyOn(ApprovalsService, "listApprovalActionsEndpoint").mockResolvedValue({
    data: { data: [] },
  } as never)
  vi.spyOn(ApprovalsService, "listExecutionsEndpoint").mockResolvedValue({
    data: { data: [] },
  } as never)
})
afterEach(() => vi.restoreAllMocks())

it("展示前后值，提交期间防重复，并在并发冲突后读取服务端状态", async () => {
  let fail!: (error: unknown) => void
  const approve = vi
    .spyOn(ApprovalsService, "approveRequestEndpoint")
    .mockImplementation(
      () =>
        new Promise((_, reject) => {
          fail = reject
        }) as never,
    )
  show()
  const button = await screen.findByRole("button", { name: "批准" })
  expect(screen.getByText("99.00")).toBeVisible()
  expect(screen.getByText("120.00")).toBeVisible()
  expect(screen.queryByRole("button", { name: "执行已批准请求" })).toBeNull()
  fireEvent.click(button)
  fireEvent.click(button)
  expect(button).toBeDisabled()
  expect(approve).toHaveBeenCalledTimes(1)
  vi.mocked(ApprovalsService.getApprovalRequestEndpoint).mockResolvedValue({
    data: {
      ...detail,
      status: "approved",
      can_review: false,
      can_execute: true,
    },
  } as never)
  fail({ status: 409 })
  expect(
    await screen.findByRole("button", { name: "执行已批准请求" }),
  ).toBeVisible()
  expect(screen.queryByRole("button", { name: "批准" })).toBeNull()
})

it("按服务端权限和到期信息隐藏审批按钮", async () => {
  vi.mocked(ApprovalsService.getApprovalRequestEndpoint).mockResolvedValue({
    data: { ...detail, can_review: false, deadline_passed: true },
  } as never)
  show()
  expect(await screen.findByText("审批时限已过")).toBeVisible()
  expect(screen.queryByRole("button", { name: "批准" })).toBeNull()
})

it("拒绝需要非空理由，提交时使用修剪后的值", async () => {
  const reject = vi
    .spyOn(ApprovalsService, "rejectRequestEndpoint")
    .mockResolvedValue({ data: detail } as never)
  show()
  const reason = await screen.findByRole("textbox", { name: "拒绝理由" })
  const button = screen.getByRole("button", { name: "拒绝" })
  fireEvent.change(reason, { target: { value: "   " } })
  expect(button).toBeDisabled()
  fireEvent.change(reason, { target: { value: "  毛利不足  " } })
  await act(async () => {
    fireEvent.click(button)
  })
  expect(reject).toHaveBeenCalledWith({
    path: { request_id: detail.id },
    body: { reason: "毛利不足" },
  })
})
