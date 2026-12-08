import { createFileRoute } from "@tanstack/react-router"
import {
  BarChart3,
  Bot,
  CheckCircle,
  ChevronDown,
  ChevronUp,
  Loader2,
  MessageSquare,
  Plus,
  Send,
  Square,
  Trash2,
  User,
  Wrench,
} from "lucide-react"
import { useCallback, useEffect, useRef, useState } from "react"
import type { AnalysisConversationPublic } from "@/client"
import { AnalysisAgentService } from "@/client"

const API_BASE_URL = import.meta.env.VITE_API_URL ?? ""

export const Route = createFileRoute("/_layout/analysis")({
  component: AnalysisPage,
})

// ---------------------------------------------------------------------------
// 类型定义
// ---------------------------------------------------------------------------

interface ToolStatus {
  tool: string
  tool_call_id?: string | null
  status: "running" | "success" | "degraded" | "error"
}

interface ReportMetric {
  name: string
  label: string | null
  value: string | null
  unit: string | null
  currency: string | null
}

interface ReportSection {
  kind: "conclusion" | "inference" | "recommendation" | "limitation"
  text: string
  evidence_ids: string[]
}

interface AnalysisReport {
  query: string
  status: "complete" | "partial" | "degraded"
  conclusion: string
  metrics: ReportMetric[]
  sections: ReportSection[]
}

interface ChatMessage {
  id: string
  type: "human" | "ai"
  content: string
  tools?: ToolStatus[]
  report?: AnalysisReport
  structured?: boolean
}

// 后端 Checkpointer 历史消息的形状
interface HistoryMessage {
  type: "human" | "ai"
  content: string
  report?: AnalysisReport | null
  structured?: boolean
}

// 单条回答最大字符数，防止异常流无限累积
const MAX_ANSWER_CHARS = 50_000

function createMessageId() {
  return `${Date.now()}-${Math.random().toString(36).slice(2)}`
}

/**
 * 判断流式积累的文本是否像结构化报告（JSON 或 ```json 围栏）。
 * 用于流式期间隐藏原始 JSON token，改由 report 卡片呈现。
 */
function looksStructured(text: string): boolean {
  const trimmed = text.trimStart()
  return trimmed.startsWith("{") || trimmed.startsWith("```")
}

// ---------------------------------------------------------------------------
// SSE 解析（复用 KB Agent 页面模式）
// ---------------------------------------------------------------------------

async function readSSEStream(
  response: Response,
  onEvent: (event: string, data: unknown) => void,
  signal: AbortSignal,
) {
  if (!response.body) {
    throw new Error("当前浏览器不支持读取流式响应。")
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ""

  function dispatchFrame(frame: string) {
    let eventName = "message"
    const dataLines: string[] = []
    for (const line of frame.split(/\r?\n/)) {
      if (line.startsWith("event:")) eventName = line.slice(6).trim()
      else if (line.startsWith("data:"))
        dataLines.push(line.slice(5).trimStart())
    }
    if (dataLines.length === 0) return
    try {
      onEvent(eventName, JSON.parse(dataLines.join("\n")))
    } catch {
      console.error("无法解析 SSE 数据：", dataLines.join("\n"))
    }
  }

  try {
    while (true) {
      if (signal.aborted) break
      const { value, done } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      const frames = buffer.replace(/\r\n/g, "\n").split("\n\n")
      buffer = frames.pop() ?? ""
      for (const frame of frames) {
        if (frame.trim()) dispatchFrame(frame)
      }
    }
    buffer += decoder.decode()
    if (buffer.trim()) dispatchFrame(buffer)
  } finally {
    if (signal.aborted) await reader.cancel().catch(() => undefined)
    reader.releaseLock()
  }
}

// ---------------------------------------------------------------------------
// 子组件：结构化报告卡片
// ---------------------------------------------------------------------------

function ReportCard({ report }: { report: AnalysisReport }) {
  const [expanded, setExpanded] = useState(true)

  const statusLabel: Record<string, string> = {
    complete: "分析完整",
    partial: "部分完成",
    degraded: "数据不足",
  }
  const statusColor: Record<string, string> = {
    complete: "text-green-600 dark:text-green-400",
    partial: "text-amber-600 dark:text-amber-400",
    degraded: "text-muted-foreground",
  }

  const sectionLabel: Record<string, string> = {
    conclusion: "结论",
    inference: "推断",
    recommendation: "建议",
    limitation: "限制",
  }

  return (
    <div className="mt-3 rounded-lg border bg-muted/30">
      <button
        type="button"
        onClick={() => setExpanded((v) => !v)}
        className="flex w-full items-center justify-between px-4 py-3 text-left"
      >
        <div className="flex items-center gap-2 text-sm font-medium">
          <BarChart3 size={15} className="shrink-0 text-muted-foreground" />
          <span>结构化分析报告</span>
          <span
            className={`text-xs ${statusColor[report.status] ?? "text-muted-foreground"}`}
          >
            · {statusLabel[report.status] ?? report.status}
          </span>
        </div>
        {expanded ? (
          <ChevronUp size={15} className="text-muted-foreground" />
        ) : (
          <ChevronDown size={15} className="text-muted-foreground" />
        )}
      </button>

      {expanded && (
        <div className="border-t px-4 pb-4 pt-3 text-sm">
          {/* 结论 */}
          <p className="font-medium text-foreground">{report.conclusion}</p>

          {/* 关键指标 */}
          {report.metrics.length > 0 && (
            <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-3">
              {report.metrics.map((m) => (
                <div
                  key={m.name}
                  className="rounded-md border bg-background px-3 py-2"
                >
                  <p className="text-xs text-muted-foreground">
                    {m.label ?? m.name}
                  </p>
                  <p className="mt-0.5 font-tabular-nums font-medium">
                    {m.value ?? "—"}
                    {m.unit === "money" && m.currency
                      ? ` ${m.currency}`
                      : m.unit && m.unit !== "money"
                        ? ` ${m.unit}`
                        : ""}
                  </p>
                </div>
              ))}
            </div>
          )}

          {/* 段落：推断/建议/限制 */}
          {report.sections.length > 0 && (
            <div className="mt-3 space-y-2">
              {report.sections.map((s, i) => (
                <div
                  key={i}
                  className={`rounded-md px-3 py-2 text-xs ${
                    s.kind === "limitation"
                      ? "border border-amber-500/30 bg-amber-500/5 text-amber-700 dark:text-amber-400"
                      : s.kind === "recommendation"
                        ? "border border-blue-500/30 bg-blue-500/5 text-blue-700 dark:text-blue-400"
                        : "border bg-muted/50 text-muted-foreground"
                  }`}
                >
                  <span className="mr-1 font-semibold">
                    [{sectionLabel[s.kind] ?? s.kind}]
                  </span>
                  {s.text}
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  )
}

// ---------------------------------------------------------------------------
// 主页面
// ---------------------------------------------------------------------------

function AnalysisPage() {
  const [conversations, setConversations] = useState<
    AnalysisConversationPublic[]
  >([])
  const [activeConversationId, setActiveConversationId] = useState<
    string | null
  >(null)
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [input, setInput] = useState("")

  const [loadingConversations, setLoadingConversations] = useState(true)
  const [loadingMessages, setLoadingMessages] = useState(false)
  const [sending, setSending] = useState(false)
  const [error, setError] = useState("")

  const abortControllerRef = useRef<AbortController | null>(null)
  const messagesEndRef = useRef<HTMLDivElement | null>(null)
  const activeConvIdRef = useRef<string | null>(null)

  useEffect(() => {
    activeConvIdRef.current = activeConversationId
  }, [activeConversationId])

  const scrollToBottom = useCallback(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth", block: "end" })
  }, [])

  useEffect(() => {
    scrollToBottom()
  }, [messages, scrollToBottom])

  // 加载会话列表
  const loadConversations = useCallback(async () => {
    setLoadingConversations(true)
    setError("")
    try {
      const result = await AnalysisAgentService.agentListAnalysisConversations()
      setConversations(result.data?.data ?? [])
    } catch (err) {
      console.error(err)
      setError("加载会话列表失败。")
    } finally {
      setLoadingConversations(false)
    }
  }, [])

  useEffect(() => {
    void loadConversations()
  }, [loadConversations])

  // 加载指定会话的历史消息（来自 Checkpointer）
  async function loadMessages(conversationId: string) {
    setLoadingMessages(true)
    setError("")
    setMessages([])
    try {
      const result =
        await AnalysisAgentService.agentReadAnalysisConversationMessages({
          path: { conversation_id: conversationId },
        })
      const data = (result.data as { data?: HistoryMessage[] } | undefined)?.data
      const items = data ?? []
      setMessages(
        items.map((item, index) => ({
          id: `${conversationId}-${index}`,
          type: item.type,
          content: item.content,
          report: item.report ?? undefined,
          structured: item.structured ?? false,
        })),
      )
    } catch (err) {
      console.error(err)
      setError("加载历史消息失败。")
    } finally {
      setLoadingMessages(false)
    }
  }

  // 创建会话
  async function createConversation(title: string): Promise<string | null> {
    try {
      const result = await AnalysisAgentService.agentCreateAnalysisConversation(
        {
          body: { title },
        },
      )
      const conv = result.data as AnalysisConversationPublic
      setConversations((prev) => [conv, ...prev])
      setActiveConversationId(conv.id)
      activeConvIdRef.current = conv.id
      setMessages([])
      return conv.id
    } catch (err) {
      console.error(err)
      setError("创建会话失败。")
      return null
    }
  }

  // 删除会话
  async function handleDeleteConversation(
    e: React.MouseEvent,
    conv: AnalysisConversationPublic,
  ) {
    e.stopPropagation()
    if (!window.confirm(`确定删除会话「${conv.title}」吗？`)) return
    if (activeConversationId === conv.id && sending)
      abortControllerRef.current?.abort()
    try {
      await AnalysisAgentService.agentDeleteAnalysisConversation({
        path: { conversation_id: conv.id },
      })
      const remaining = conversations.filter((c) => c.id !== conv.id)
      setConversations(remaining)
      if (activeConversationId === conv.id) {
        setActiveConversationId(null)
        setMessages([])
        if (remaining.length > 0) {
          setActiveConversationId(remaining[0].id)
        }
      }
    } catch (err) {
      console.error(err)
      setError("删除会话失败。")
    }
  }

  // 处理 SSE 事件
  function handleAgentEvent(
    event: string,
    data: unknown,
    assistantMessageId: string,
  ) {
    const payload = data as Record<string, unknown>

    switch (event) {
      case "token": {
        const content = payload.content
        if (typeof content !== "string" || !content) break
        setMessages((prev) =>
          prev.map((m) =>
            m.id === assistantMessageId
              ? {
                  ...m,
                  content: (m.content + content).slice(0, MAX_ANSWER_CHARS),
                }
              : m,
          ),
        )
        break
      }

      case "tool_start": {
        const tool = String(payload.tool ?? "unknown")
        const tool_call_id = payload.tool_call_id as string | null
        setMessages((prev) =>
          prev.map((m) => {
            if (m.id !== assistantMessageId) return m
            return {
              ...m,
              tools: [
                ...(m.tools ?? []),
                { tool, tool_call_id, status: "running" as const },
              ],
            }
          }),
        )
        break
      }

      case "tool_end": {
        const tool = String(payload.tool ?? "unknown")
        const tool_call_id = payload.tool_call_id as string | null
        const status = String(
          payload.status ?? "success",
        ) as ToolStatus["status"]
        setMessages((prev) =>
          prev.map((m) => {
            if (m.id !== assistantMessageId) return m
            return {
              ...m,
              tools: (m.tools ?? []).map((t) => {
                const matches = tool_call_id
                  ? t.tool_call_id === tool_call_id
                  : t.tool === tool && t.status === "running"
                return matches ? { ...t, status } : t
              }),
            }
          }),
        )
        break
      }

      case "report": {
        const raw = payload.report
        if (!raw) break
        const report = raw as AnalysisReport
        setMessages((prev) =>
          prev.map((m) =>
            m.id === assistantMessageId
              ? { ...m, report, structured: true }
              : m,
          ),
        )
        break
      }

      case "done": {
        const answer = payload.answer
        const structured = payload.structured !== false
        setMessages((prev) =>
          prev.map((m) =>
            m.id === assistantMessageId
              ? {
                  ...m,
                  content: typeof answer === "string" ? answer : m.content,
                  structured,
                }
              : m,
          ),
        )
        break
      }

      case "error":
        setError(
          typeof payload.message === "string"
            ? payload.message
            : "Agent 执行失败。",
        )
        break
    }
  }

  // 发送消息
  async function handleSendMessage() {
    const query = input.trim()
    if (!query || sending) return

    let conversationId = activeConversationId
    if (!conversationId) {
      conversationId = await createConversation(query.slice(0, 40))
      if (!conversationId) return
    }

    const userMsg: ChatMessage = {
      id: createMessageId(),
      type: "human",
      content: query,
    }
    const assistantMsgId = createMessageId()
    const assistantMsg: ChatMessage = {
      id: assistantMsgId,
      type: "ai",
      content: "",
      tools: [],
      structured: false,
    }

    setMessages((prev) => [...prev, userMsg, assistantMsg])
    setInput("")
    setSending(true)
    setError("")

    const controller = new AbortController()
    abortControllerRef.current = controller

    try {
      const res = await fetch(`${API_BASE_URL}/api/v1/agent/analysis/stream`, {
        method: "POST",
        credentials: "include",
        headers: {
          "Content-Type": "application/json",
          Accept: "text/event-stream",
        },
        body: JSON.stringify({ session_id: conversationId, query }),
        signal: controller.signal,
      })

      if (!res.ok) {
        console.error("Agent 请求失败：", res.status, await res.text())
        throw new Error(`请求失败：HTTP ${res.status}`)
      }

      await readSSEStream(
        res,
        (event, data) => handleAgentEvent(event, data, assistantMsgId),
        controller.signal,
      )
    } catch (err) {
      if (controller.signal.aborted) {
        setMessages((prev) =>
          prev.filter(
            (m) =>
              m.id !== assistantMsgId ||
              m.content.length > 0 ||
              (m.tools?.length ?? 0) > 0,
          ),
        )
      } else {
        console.error(err)
        setError(err instanceof Error ? err.message : "Agent 请求失败。")
      }
    } finally {
      if (abortControllerRef.current === controller)
        abortControllerRef.current = null
      setSending(false)
      void loadConversations()
    }
  }

  function handleStopGeneration() {
    abortControllerRef.current?.abort()
  }

  return (
    <div className="flex h-[calc(100vh-4rem)] min-h-[600px] overflow-hidden">
      {/* 左侧会话列表 */}
      <aside className="flex w-64 shrink-0 flex-col border-r">
        <div className="border-b p-4">
          <div className="flex items-center justify-between">
            <h2 className="font-semibold">经营分析</h2>
            <button
              type="button"
              onClick={() => void createConversation("新建分析")}
              className="rounded-md p-1.5 hover:bg-accent"
              title="新建分析会话"
            >
              <Plus size={16} />
            </button>
          </div>
        </div>

        <div className="flex-1 overflow-y-auto">
          {loadingConversations ? (
            <div className="flex items-center justify-center p-6">
              <Loader2
                size={18}
                className="animate-spin text-muted-foreground"
              />
            </div>
          ) : conversations.length === 0 ? (
            <p className="p-4 text-center text-sm text-muted-foreground">
              暂无会话，发送第一条消息自动创建。
            </p>
          ) : (
            conversations.map((conv) => (
              <div
                key={conv.id}
                className={`group flex w-full items-center gap-2 px-4 py-2.5 text-left text-sm hover:bg-accent ${
                  activeConversationId === conv.id
                    ? "bg-accent font-medium"
                    : ""
                }`}
              >
                <button
                  type="button"
                  onClick={() => {
                    if (activeConversationId === conv.id && !sending) return
                    setActiveConversationId(conv.id)
                    void loadMessages(conv.id)
                  }}
                  className="flex min-w-0 flex-1 items-center gap-2 text-left"
                >
                  <MessageSquare
                    size={14}
                    className="shrink-0 text-muted-foreground"
                  />
                  <span className="truncate">{conv.title}</span>
                </button>
                <button
                  type="button"
                  aria-label="删除会话"
                  onClick={(e) => void handleDeleteConversation(e, conv)}
                  className="shrink-0 rounded p-1 opacity-0 hover:bg-destructive/10 hover:text-destructive group-hover:opacity-100"
                >
                  <Trash2 size={13} />
                </button>
              </div>
            ))
          )}
        </div>
      </aside>

      {/* 右侧对话区 */}
      <main className="flex flex-1 flex-col overflow-hidden">
        {/* 消息区 */}
        <div className="flex-1 overflow-y-auto p-6">
          {loadingMessages && (
            <div className="flex items-center justify-center gap-2 py-16 text-sm text-muted-foreground">
              <Loader2 size={16} className="animate-spin" />
              正在加载历史消息...
            </div>
          )}

          {!loadingMessages && messages.length === 0 && (
            <div className="flex h-full flex-col items-center justify-center gap-4 text-center text-muted-foreground">
              <BarChart3 size={40} className="opacity-30" />
              <div>
                <p className="font-medium text-foreground">经营分析 Agent</p>
                <p className="mt-1 text-sm">
                  输入经营问题，Agent 自动调用工具分析数据，输出结构化报告。
                </p>
              </div>
            </div>
          )}

          {messages.map((message) => (
            <div
              key={message.id}
              className={`mb-6 flex gap-3 ${
                message.type === "human" ? "justify-end" : "justify-start"
              }`}
            >
              {message.type === "ai" && (
                <div className="flex size-8 shrink-0 items-center justify-center rounded-full border bg-background">
                  <Bot size={15} />
                </div>
              )}

              <div
                className={`max-w-2xl ${
                  message.type === "human"
                    ? "rounded-2xl bg-primary px-4 py-2.5 text-primary-foreground"
                    : "flex-1"
                }`}
              >
                {/* 工具执行过程 */}
                {message.type === "ai" &&
                  message.tools &&
                  message.tools.length > 0 && (
                    <div className="mb-3 space-y-1.5 rounded-md border bg-muted/40 p-3 text-xs">
                      {message.tools.map((t, i) => (
                        <div key={i} className="flex items-center gap-2">
                          <Wrench
                            size={12}
                            className="shrink-0 text-muted-foreground"
                          />
                          <span className="font-mono">{t.tool}</span>
                          {t.status === "running" && (
                            <Loader2
                              size={11}
                              className="animate-spin text-muted-foreground"
                            />
                          )}
                          {t.status === "success" && (
                            <CheckCircle size={11} className="text-green-600" />
                          )}
                          {t.status === "error" && (
                            <span className="text-destructive">失败</span>
                          )}
                        </div>
                      ))}
                    </div>
                  )}

                {/* 回答文本 */}
                {message.type === "ai" && message.content && (
                  <p className="whitespace-pre-wrap break-words text-sm leading-relaxed">
                    {/* 模型输出结构化 JSON 时内容由 report 卡片呈现，文本区隐藏 */}
                    {message.structured && message.report
                      ? null
                      : looksStructured(message.content) && sending
                        ? "正在生成结构化报告..."
                        : message.content}
                  </p>
                )}

                {message.type === "human" && (
                  <p className="whitespace-pre-wrap break-words text-sm">
                    {message.content}
                  </p>
                )}

                {/* 结构化报告卡片 */}
                {message.report && <ReportCard report={message.report} />}

                {/* 流式中无内容提示 */}
                {message.type === "ai" &&
                  !message.content &&
                  !message.report &&
                  sending && (
                    <span className="inline-flex items-center gap-1 text-sm text-muted-foreground">
                      <Loader2 size={12} className="animate-spin" />
                      分析中...
                    </span>
                  )}
              </div>

              {message.type === "human" && (
                <div className="flex size-8 shrink-0 items-center justify-center rounded-full border bg-background">
                  <User size={15} />
                </div>
              )}
            </div>
          ))}

          {error && (
            <div className="mx-auto max-w-xl rounded-md border border-destructive/30 bg-destructive/5 px-4 py-2.5 text-sm text-destructive">
              {error}
            </div>
          )}

          <div ref={messagesEndRef} />
        </div>

        {/* 输入区 */}
        <div className="border-t p-4">
          <div className="mx-auto max-w-3xl">
            <div className="flex items-end gap-3 rounded-xl border bg-background p-3 shadow-sm">
              <textarea
                value={input}
                onChange={(e) => setInput(e.target.value)}
                onKeyDown={(e) => {
                  if (
                    e.key === "Enter" &&
                    !e.shiftKey &&
                    !e.nativeEvent.isComposing
                  ) {
                    e.preventDefault()
                    void handleSendMessage()
                  }
                }}
                placeholder="输入经营问题，例如：最近一个月销售趋势如何？"
                rows={2}
                disabled={sending}
                className="max-h-40 min-h-12 flex-1 resize-y bg-transparent text-sm outline-none placeholder:text-muted-foreground disabled:opacity-50"
              />
              {sending ? (
                <button
                  type="button"
                  onClick={handleStopGeneration}
                  className="inline-flex shrink-0 items-center gap-2 rounded-md bg-destructive px-4 py-2 text-sm font-medium text-destructive-foreground"
                >
                  <Square size={14} />
                  停止
                </button>
              ) : (
                <button
                  type="button"
                  onClick={() => void handleSendMessage()}
                  disabled={!input.trim()}
                  className="inline-flex shrink-0 items-center gap-2 rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground disabled:cursor-not-allowed disabled:opacity-50"
                >
                  <Send size={14} />
                  发送
                </button>
              )}
            </div>
            <p className="mt-2 text-center text-xs text-muted-foreground">
              分析建议仅供参考，不直接触发任何业务执行。
            </p>
          </div>
        </div>
      </main>
    </div>
  )
}
