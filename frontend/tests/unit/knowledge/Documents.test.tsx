import { fireEvent, render, screen } from "@testing-library/react"
import type { ComponentType, ReactNode } from "react"
import { afterEach, expect, it, vi } from "vitest"
import { DocumentsService, KnowledgeBasesService } from "@/client"
import { Route } from "@/routes/_layout/knowledge-bases.$knowledgeBaseId.index"

vi.mock("@tanstack/react-router", () => ({
  createFileRoute: () => (options: unknown) => ({
    options,
    useParams: () => ({ knowledgeBaseId: "k" }),
  }),
  Link: ({ children }: { children: ReactNode }) => (
    <a href="/knowledge-bases">{children}</a>
  ),
}))
afterEach(() => vi.restoreAllMocks())
it("旧文档页面保留分块查看并将文档内容作为纯文本展示", async () => {
  vi.spyOn(KnowledgeBasesService, "basesReadKnowledgeBase").mockResolvedValue({
    data: { id: "k", name: "定价资料" },
  } as never)
  vi.spyOn(DocumentsService, "readDocuments").mockResolvedValue({
    data: { data: [{ id: "d", filename: "规则.txt", size: 10 }] },
  } as never)
  vi.spyOn(DocumentsService, "readDocumentChunks").mockResolvedValue({
    data: {
      data: [
        {
          id: "c",
          chunk_index: 0,
          character_count: 30,
          content: '<img src=x onerror="alert(1)">',
        },
      ],
    },
  } as never)
  const Page = Route.options.component as ComponentType
  render(<Page />)
  fireEvent.click(await screen.findByText("规则.txt"))
  expect(
    await screen.findByText('<img src=x onerror="alert(1)">'),
  ).toBeVisible()
  expect(document.querySelector("img")).toBeNull()
})
