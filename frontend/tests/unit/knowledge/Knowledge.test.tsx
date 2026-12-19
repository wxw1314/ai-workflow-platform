import { act, fireEvent, render, screen, waitFor } from "@testing-library/react"
import type { ComponentType, ReactNode } from "react"
import { afterEach, expect, it, vi } from "vitest"
import { KnowledgeBasesService } from "@/client"
import { Route } from "@/routes/_layout/knowledge-bases"

vi.mock("@/hooks/useAuth", () => ({
  default: () => ({ user: { id: "owner" } }),
}))
vi.mock("@tanstack/react-router", async (original) => ({
  ...(await original<typeof import("@tanstack/react-router")>()),
  Link: ({ children }: { children: ReactNode }) => (
    <a href="/knowledge-bases/k">{children}</a>
  ),
  useRouterState: () => "/knowledge-bases",
}))
afterEach(() => vi.restoreAllMocks())
it("分类筛选使用服务端分页，并忽略旧分类晚到的响应", async () => {
  let finish!: (value: unknown) => void
  const list = vi
    .spyOn(KnowledgeBasesService, "basesReadKnowledgeBases")
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve
        }) as never,
    )
    .mockResolvedValue({
      data: {
        data: [
          {
            id: "k",
            name: "<script>alert(1)</script>",
            category: "pricing_strategy",
          },
        ],
        count: 1,
      },
    } as never)
  const Page = Route.options.component as ComponentType
  render(<Page />)
  await waitFor(() => expect(list).toHaveBeenCalledTimes(1))
  fireEvent.change(screen.getByLabelText("筛选经营分类"), {
    target: { value: "pricing_strategy" },
  })
  expect(await screen.findByText("<script>alert(1)</script>")).toBeVisible()
  expect(document.querySelector("script")).toBeNull()
  expect(list.mock.calls[0][0]?.signal?.aborted).toBe(true)
  expect(list.mock.calls[1][0]?.query).toEqual({
    skip: 0,
    limit: 20,
    category: "pricing_strategy",
  })
  await act(async () =>
    finish({ data: { data: [{ id: "old", name: "过期结果" }], count: 1 } }),
  )
  expect(screen.queryByText("过期结果")).toBeNull()
  expect(screen.getByText("管理文档 →")).toBeVisible()
})

it("编辑知识库保留经营分类，并将所选分类保存给服务端", async () => {
  vi.spyOn(KnowledgeBasesService, "basesReadKnowledgeBases").mockResolvedValue({
    data: {
      data: [{ id: "k", name: "定价文档", category: "pricing_strategy" }],
      count: 1,
    },
  } as never)
  const save = vi
    .spyOn(KnowledgeBasesService, "basesUpdateKnowledgeBase")
    .mockResolvedValue({ data: {} } as never)
  const Page = Route.options.component as ComponentType
  render(<Page />)
  fireEvent.click(await screen.findByTitle("编辑"))
  expect(screen.getByLabelText("经营分类")).toHaveValue("pricing_strategy")
  fireEvent.change(screen.getByLabelText("经营分类"), {
    target: { value: "business_rules" },
  })
  fireEvent.click(screen.getByText("保存", { exact: true }))
  await waitFor(() =>
    expect(save).toHaveBeenCalledWith({
      path: { id: "k" },
      body: { name: "定价文档", description: null, category: "business_rules" },
    }),
  )
  await waitFor(() => expect(screen.queryByText("编辑知识库")).toBeNull())
})
