import { act, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { AnalysisAgentService } from "@/client"
import { Route } from "@/routes/_layout/analysis"

const AnalysisPage = Route.options.component as React.ComponentType
const conversations = [
  { id: "sales", title: "销量" },
  { id: "prices", title: "竞品" },
]
const history = (content: string) => ({
  data: { data: [{ type: "human", content }] },
})
const event = (name: string, data: unknown) =>
  `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`

function send(text: string) {
  fireEvent.change(screen.getByRole("textbox", { name: "经营问题" }), {
    target: { value: text },
  })
  fireEvent.click(screen.getByRole("button", { name: "发送" }))
}

beforeEach(() => {
  sessionStorage.clear()
  Element.prototype.scrollIntoView = vi.fn()
  vi.spyOn(
    AnalysisAgentService,
    "agentListAnalysisConversations",
  ).mockResolvedValue({
    data: { data: conversations },
  } as never)
  vi.spyOn(
    AnalysisAgentService,
    "agentReadAnalysisConversationMessages",
  ).mockResolvedValue({
    data: { data: [] },
  } as never)
})
afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe("经营分析页面", () => {
  it("停止后不展示待完成的报告，并使用原会话与问题重试", async () => {
    const encode = new TextEncoder()
    const body = new ReadableStream({
      start(controller) {
        controller.enqueue(
          encode.encode(
            event("report", {
              query: "诊断销量",
              status: "complete",
              conclusion: "旧的待完成报告",
              metrics: [],
              sections: [],
            }),
          ),
        )
      },
    })
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response(body))
      .mockResolvedValueOnce(
        new Response(event("done", { answer: "已完成", structured: false })),
      )
    vi.stubGlobal("fetch", fetchMock)
    render(<AnalysisPage />)
    fireEvent.click(await screen.findByRole("button", { name: "销量" }))
    await waitFor(() => expect(screen.getByRole("textbox")).toBeEnabled())
    send("诊断销量")
    expect(await screen.findByText("分析中...")).toBeVisible()
    fireEvent.click(screen.getByRole("button", { name: "停止" }))
    expect(await screen.findByText("分析已停止。")).toBeVisible()
    expect(screen.queryByText("旧的待完成报告")).not.toBeInTheDocument()
    expect(fetchMock.mock.calls[0][1].signal.aborted).toBe(true)

    fireEvent.click(screen.getByRole("button", { name: "重试分析" }))
    expect(await screen.findByText("已完成")).toBeVisible()
    expect(JSON.parse(fetchMock.mock.calls[1][1].body)).toEqual({
      query: "诊断销量",
      session_id: "sales",
    })
  })

  it("明确提示断线，且重复和乱序的工具事件只显示一次", async () => {
    const tool = { tool: "compare_competitor_prices", tool_call_id: "1" }
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValue(
          new Response(
            event("tool_end", { ...tool, status: "degraded" }) +
              event("tool_start", tool) +
              event("tool_end", { ...tool, status: "degraded" }),
          ),
        ),
    )
    render(<AnalysisPage />)
    fireEvent.click(await screen.findByRole("button", { name: "竞品" }))
    await waitFor(() => expect(screen.getByRole("textbox")).toBeEnabled())
    send("分析竞品")
    expect(await screen.findByText(/连接中断/)).toBeVisible()
    expect(screen.getAllByText(tool.tool)).toHaveLength(1)
    expect(screen.getByText("降级")).toBeVisible()
    expect(screen.getByRole("button", { name: "重试分析" })).toBeEnabled()
  })

  it("快速切换后隔离晚到的会话历史，刷新选中已授权会话", async () => {
    const read = vi.mocked(
      AnalysisAgentService.agentReadAnalysisConversationMessages,
    )
    let resolveSales!: (response: unknown) => void
    read.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveSales = resolve
        }) as never,
    )
    read.mockResolvedValue(history("竞品历史") as never)
    const page = render(<AnalysisPage />)
    fireEvent.click(await screen.findByRole("button", { name: "销量" }))
    fireEvent.click(screen.getByRole("button", { name: "竞品" }))
    expect(await screen.findByText("竞品历史")).toBeVisible()
    expect(read.mock.calls[0][0]?.signal?.aborted).toBe(true)
    await act(async () => resolveSales(history("销量历史")))
    expect(screen.queryByText("销量历史")).not.toBeInTheDocument()
    page.unmount()
    render(<AnalysisPage />)
    expect(await screen.findByText("竞品历史")).toBeVisible()
  })
  it("切换会话后两个分析独立运行，停止和晚到结果只影响原会话", async () => {
    const streams: ReadableStreamDefaultController<Uint8Array>[] = []
    const fetchMock = vi.fn().mockImplementation(() =>
      Promise.resolve(
        new Response(
          new ReadableStream<Uint8Array>({
            start(controller) {
              streams.push(controller)
            },
          }),
        ),
      ),
    )
    vi.stubGlobal("fetch", fetchMock)
    const page = render(<AnalysisPage />)
    fireEvent.click(await screen.findByRole("button", { name: "销量" }))
    await waitFor(() => expect(screen.getByRole("textbox")).toBeEnabled())
    send("诊断销量")
    await screen.findByRole("button", { name: "停止" })
    fireEvent.click(screen.getByRole("button", { name: /竞品/ }))
    await waitFor(() => expect(screen.getByRole("textbox")).toBeEnabled())
    expect(fetchMock.mock.calls[0][1].signal.aborted).toBe(false)
    send("诊断竞品")
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2))
    fireEvent.click(screen.getByRole("button", { name: "停止" }))
    expect(await screen.findByText("分析已停止。")).toBeVisible()
    expect(fetchMock.mock.calls[0][1].signal.aborted).toBe(false)
    expect(fetchMock.mock.calls[1][1].signal.aborted).toBe(true)
    await act(async () => {
      streams[0].enqueue(
        new TextEncoder().encode(
          event("done", { answer: "销量完成", structured: false }),
        ),
      )
      streams[0].close()
    })
    expect(screen.queryByText("销量完成")).not.toBeInTheDocument()
    expect(screen.getByRole("button", { name: "重试分析" })).toBeVisible()
    fireEvent.click(screen.getByRole("button", { name: /销量/ }))
    expect(await screen.findByText("销量完成")).toBeVisible()
    expect(
      screen.queryByRole("button", { name: "重试分析" }),
    ).not.toBeInTheDocument()
    expect(screen.queryByText("分析已停止。")).not.toBeInTheDocument()
    page.unmount()
  })

  it("卸载页面会停止所有会话中的请求", async () => {
    const fetchMock = vi
      .fn()
      .mockImplementation(() =>
        Promise.resolve(new Response(new ReadableStream())),
      )
    vi.stubGlobal("fetch", fetchMock)
    const page = render(<AnalysisPage />)
    fireEvent.click(await screen.findByRole("button", { name: "销量" }))
    await waitFor(() => expect(screen.getByRole("textbox")).toBeEnabled())
    send("销量分析")
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1))
    fireEvent.click(screen.getByRole("button", { name: /竞品/ }))
    await waitFor(() => expect(screen.getByRole("textbox")).toBeEnabled())
    send("竞品分析")
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2))
    page.unmount()
    expect(fetchMock.mock.calls.every((call) => call[1].signal.aborted)).toBe(
      true,
    )
  })
  it("创建目标不可访问时在弹框内提示，并允许重试", async () => {
    const create = vi
      .spyOn(AnalysisAgentService, "agentCreateAnalysisConversation")
      .mockRejectedValueOnce({
        isAxiosError: true,
        response: { status: 422, data: { detail: "target not found" } },
      })
      .mockResolvedValueOnce({ data: { id: "new", title: "新分析" } } as never)
    render(<AnalysisPage />)
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "新建分析会话" }),
      ).toBeEnabled(),
    )
    fireEvent.click(screen.getByRole("button", { name: "新建分析会话" }))
    fireEvent.change(screen.getByLabelText("会话标题"), {
      target: { value: "新分析" },
    })
    fireEvent.click(screen.getByRole("button", { name: "确认" }))
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "所选分析对象不存在或当前账号无权访问",
    )
    expect(screen.getByRole("dialog")).toBeVisible()
    fireEvent.click(screen.getByRole("button", { name: "确认" }))
    await waitFor(() =>
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
    )
    expect(create).toHaveBeenCalledTimes(2)
    expect(await screen.findByRole("button", { name: "新分析" })).toBeVisible()
  })
})
