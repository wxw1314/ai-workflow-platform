// 后端报告上限按 100,000 个字符计算。客户端按 UTF-8 字节限制单个 SSE 事件，
// 为中文的多字节编码、JSON 转义和 SSE 帧头留出空间。
const MAX_EVENT_BYTES = 512 * 1024
const MAX_EVENT_IDS = 10_000

// 将 fetch 返回的字节流拆成 SSE 事件。只有合法的 done 或 error 帧可以结束本次读取。
// 网络关闭时若仍缺少终止帧，抛出断连错误，由页面决定是否显示重试入口。
export async function readAnalysisStream(
  response: Response,
  onEvent: (event: string, data: Record<string, unknown>) => void,
  signal: AbortSignal,
) {
  if (!response.body) throw new Error("当前浏览器无法读取流式响应。")
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  const encoder = new TextEncoder()
  const seen = new Set<string>()
  let buffer = ""

  function dispatch(frame: string) {
    if (encoder.encode(frame).length > MAX_EVENT_BYTES) {
      throw new Error("分析事件超过大小上限。")
    }
    let event = "message"
    let id = ""
    const lines: string[] = []
    // 一帧可包含多行 data，按换行拼回 JSON。心跳注释和没有 data 的帧会跳过。
    for (const line of frame.split(/\r\n|[\n\r]/)) {
      if (line.startsWith("event:")) event = line.slice(6).trim()
      if (line.startsWith("id:")) id = line.slice(3).trim()
      if (line.startsWith("data:")) lines.push(line.slice(5).replace(/^ /, ""))
    }
    if (!lines.length || (id && seen.has(id))) return false
    let data: unknown
    try {
      data = JSON.parse(lines.join("\n"))
    } catch {
      return false
    }
    if (!data || typeof data !== "object" || Array.isArray(data)) return false
    if (
      event === "done" &&
      typeof (data as Record<string, unknown>).answer !== "string"
    ) {
      return false
    }
    // 仅在事件提供 ID 时跨帧去重。未提供 ID 的工具事件由页面按调用 ID 合并。
    if (id) {
      if (seen.size === MAX_EVENT_IDS) throw new Error("分析事件数量超过上限。")
      seen.add(id)
    }
    onEvent(event, data as Record<string, unknown>)
    signal.throwIfAborted()
    return event === "done" || event === "error" ? event : false
  }

  // 停止时主动解除可能挂起的 reader.read()，并在收尾时释放流读取锁。
  const cancel = () => {
    void reader.cancel().catch(() => undefined)
  }
  signal.addEventListener("abort", cancel, { once: true })
  try {
    while (true) {
      signal.throwIfAborted()
      const { value, done } = await reader.read().catch(() => {
        signal.throwIfAborted()
        throw new Error("分析连接中断，未收到完成事件。")
      })
      signal.throwIfAborted()
      buffer += done
        ? decoder.decode()
        : decoder.decode(value, { stream: true })
      // 一个网络块可能只含半帧，也可能含多个事件。保留最后的残帧和单独的 CR，
      // 避免跨块的 CRLF 在规范化时被当作两次换行，导致提前分帧。
      const pendingCR = !done && buffer.endsWith("\r") ? "\r" : ""
      const normalized = (pendingCR ? buffer.slice(0, -1) : buffer).replace(
        /\r\n?/g,
        "\n",
      )
      const frames = normalized.split("\n\n")
      buffer = (frames.pop() ?? "") + pendingCR
      for (const frame of frames) {
        const terminal = dispatch(frame)
        if (terminal) return terminal
      }
      if (encoder.encode(buffer).length > MAX_EVENT_BYTES) {
        throw new Error("分析事件超过大小上限。")
      }
      if (done) break
    }
    throw new Error("分析连接中断，未收到完成事件。")
  } finally {
    signal.removeEventListener("abort", cancel)
    cancel()
    reader.releaseLock()
  }
}
