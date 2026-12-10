import { describe, expect, it, vi } from "vitest"
import { readAnalysisStream } from "@/components/Analysis/stream"

function response(...chunks: string[]) {
  const encoder = new TextEncoder()
  return new Response(
    new ReadableStream({
      start(controller) {
        for (const chunk of chunks) controller.enqueue(encoder.encode(chunk))
        controller.close()
      },
    }),
  )
}

describe("analysis SSE", () => {
  it("handles fragmented CRLF, multiline data, comments and duplicate IDs", async () => {
    const onEvent = vi.fn()
    await readAnalysisStream(
      response(
        ": ping\r\n\r\nid: 1\r\nevent: token\r",
        '\ndata: {"content":\r\ndata: "销量"}\r\n\r\nid: 1\nevent: token\ndata: {"content":"重复"}\n\n',
        'event: done\ndata: {"answer":"销量"}\n\n',
      ),
      onEvent,
      new AbortController().signal,
    )
    expect(onEvent.mock.calls).toEqual([
      ["token", { content: "销量" }],
      ["done", { answer: "销量" }],
    ])
  })

  it("requires a framed terminal event", async () => {
    await expect(
      readAnalysisStream(
        response('event: done\ndata: {"answer":"partial"}'),
        vi.fn(),
        new AbortController().signal,
      ),
    ).rejects.toThrow("连接中断")
  })

  it("dispatches a frame ending in bare CR at EOF", async () => {
    const onEvent = vi.fn()
    await expect(
      readAnalysisStream(
        response('event: done\rdata: {"answer":"完成"}\r', "\r"),
        onEvent,
        new AbortController().signal,
      ),
    ).resolves.toBe("done")
    expect(onEvent).toHaveBeenCalledOnce()
  })

  it("limits both a complete event and an unterminated event", async () => {
    for (const ending of ["", "\n\n"]) {
      await expect(
        readAnalysisStream(
          response("data: " + "销".repeat(200_000) + ending),
          vi.fn(),
          new AbortController().signal,
        ),
      ).rejects.toThrow("大小上限")
    }
  })

  it("does not deliver a queued terminal event after abort", async () => {
    const controller = new AbortController()
    const onEvent = vi.fn(() => controller.abort())
    await expect(
      readAnalysisStream(
        response(
          'event: token\ndata: {"content":"partial"}\n\nevent: done\ndata: {}\n\n',
        ),
        onEvent,
        controller.signal,
      ),
    ).rejects.toMatchObject({ name: "AbortError" })
    expect(onEvent).toHaveBeenCalledTimes(1)
  })
})
