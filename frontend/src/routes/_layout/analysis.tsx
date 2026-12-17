import { createFileRoute } from "@tanstack/react-router"
import {
  BarChart3,
  Bot,
  CheckCircle,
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
import {
  type AnalysisReport,
  parseReport,
  ReportCard,
} from "@/components/Analysis/ReportCard"
import { readAnalysisStream } from "@/components/Analysis/stream"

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
  status: "running" | "success" | "degraded" | "error" | "interrupted"
}

// 计划执行模式下的分析计划（后端 plan/replan 事件）
interface PlanStepView {
  tool: string
  purpose: string
}

interface ChatMessage {
  id: string
  type: "human" | "ai"
  content: string
  tools?: ToolStatus[]
  plan?: PlanStepView[]
  report?: AnalysisReport
  state?: "running" | "complete" | "stopped" | "failed"
  notice?: string
}

// 后端 Checkpointer 历史消息的形状
interface HistoryMessage {
  type: "human" | "ai"
  content: string
  report?: AnalysisReport | null
}

// 单条回答最大字符数，防止异常流无限累积
const MAX_ANSWER_CHARS = 50_000

function createMessageId() {
  return `${Date.now()}-${Math.random().toString(36).slice(2)}`
}

// 浏览器仅记住当前标签页选中的会话 ID。刷新时先查询服务端会话列表，
// 确认该 ID 仍属于当前账号，再读取 Checkpointer 中保存的消息和报告。
const SESSION_KEY = "analysis.activeConversation"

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
  const [changingConversation, setChangingConversation] = useState(false)
  const [error, setError] = useState("")
  const [retryQuery, setRetryQuery] = useState<string | null>(null)

  // 分别持有当前 SSE 请求和历史请求的控制器。ref 在事件处理时立即更新，
  // 可以在 React 下一次渲染前拦住重复发送，也可以在切换会话时取消旧历史请求。
  const runRef = useRef<AbortController | null>(null)
  const historyRef = useRef<AbortController | null>(null)
  const mutationRef = useRef(false)
  const messagesEndRef = useRef<HTMLDivElement | null>(null)

  const selectConversation = useCallback((id: string | null) => {
    // 输入、错误和重试问题都属于切换前的会话，随消息一起清空。
    setActiveConversationId(id)
    setMessages([])
    setInput("")
    setError("")
    setRetryQuery(null)
    if (id) sessionStorage.setItem(SESSION_KEY, id)
    else sessionStorage.removeItem(SESSION_KEY)
  }, [])

  const loadMessages = useCallback(
    async (id: string) => {
      historyRef.current?.abort()
      const controller = new AbortController()
      historyRef.current = controller
      selectConversation(id)
      setLoadingMessages(true)
      try {
        const result =
          await AnalysisAgentService.agentReadAnalysisConversationMessages({
            path: { conversation_id: id },
            signal: controller.signal,
          })
        // 旧请求可能恰好在取消时返回。写入页面前再检查一次，避免 A 会话的消息覆盖 B。
        if (controller.signal.aborted) return
        const { data: items } = result.data as { data: HistoryMessage[] }
        setMessages(
          items.map((item, index) => ({
            id: `${id}-${index}`,
            type: item.type,
            content: item.content.slice(0, MAX_ANSWER_CHARS),
            report: parseReport(item.report),
          })),
        )
        const last = items[items.length - 1]
        // 最后的用户问题尚无已保存的助手回复，刷新后仍可用该问题发起重试。
        if (last?.type === "human") {
          setRetryQuery(last.content)
          setError("这条问题还没有已保存的分析结果。")
        }
      } catch {
        if (!controller.signal.aborted) setError("加载历史消息失败。")
      } finally {
        // 旧请求的收尾不能清空新请求的控制器，也不能提前结束新会话的加载状态。
        if (historyRef.current === controller) {
          historyRef.current = null
          setLoadingMessages(false)
        }
      }
    },
    [selectConversation],
  )

  useEffect(() => {
    const controller = new AbortController()
    async function loadConversations() {
      try {
        const result =
          await AnalysisAgentService.agentListAnalysisConversations({
            signal: controller.signal,
          })
        if (controller.signal.aborted) return
        const rows = result.data?.data ?? []
        setConversations(rows)
        const saved = sessionStorage.getItem(SESSION_KEY)
        if (saved && rows.some((row) => row.id === saved))
          void loadMessages(saved)
      } catch {
        if (!controller.signal.aborted) setError("加载会话列表失败。")
      } finally {
        if (!controller.signal.aborted) setLoadingConversations(false)
      }
    }
    void loadConversations()
    return () => {
      controller.abort()
      runRef.current?.abort()
      historyRef.current?.abort()
      historyRef.current = null
    }
  }, [loadMessages])

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth", block: "end" })
  }, [messages])

  async function createConversation(title: string, signal?: AbortSignal) {
    const result = await AnalysisAgentService.agentCreateAnalysisConversation({
      body: { title },
      signal,
    })
    signal?.throwIfAborted()
    const conversation = result.data
    if (!conversation) throw new Error("创建会话失败。")
    setConversations((previous) => [conversation, ...previous])
    selectConversation(conversation.id)
    return conversation.id
  }

  async function handleNewConversation() {
    if (mutationRef.current || runRef.current || historyRef.current) return
    mutationRef.current = true
    setChangingConversation(true)
    try {
      await createConversation("新建分析")
    } catch {
      setError("创建会话失败。")
    } finally {
      mutationRef.current = false
      setChangingConversation(false)
    }
  }

  async function handleDeleteConversation(conv: AnalysisConversationPublic) {
    if (mutationRef.current || runRef.current || historyRef.current) return
    if (!window.confirm(`确定删除会话「${conv.title}」吗？`)) return
    mutationRef.current = true
    setChangingConversation(true)
    try {
      await AnalysisAgentService.agentDeleteAnalysisConversation({
        path: { conversation_id: conv.id },
      })
      const remaining = conversations.filter((item) => item.id !== conv.id)
      setConversations(remaining)
      if (activeConversationId === conv.id) {
        if (remaining[0]) void loadMessages(remaining[0].id)
        else selectConversation(null)
      }
    } catch {
      setError("删除会话失败。")
    } finally {
      mutationRef.current = false
      setChangingConversation(false)
    }
  }

  // 首次发送可以按需创建会话。重试把原问题传入同一个入口，在当前会话追加一个新回合。
  // 若首次请求断线前已写入检查点，刷新后的历史可能同时包含首次请求和重试的结果。
  async function handleSendMessage(rawQuery = input) {
    const query = rawQuery.trim()
    if (
      !query ||
      runRef.current ||
      historyRef.current ||
      mutationRef.current ||
      loadingConversations ||
      [...query].length > 2000
    )
      return
    const controller = new AbortController()
    runRef.current = controller
    setSending(true)
    setError("")
    setRetryQuery(null)

    let conversationId = activeConversationId
    const assistantId = createMessageId()
    // 报告可以早于 done 到达。先在本次请求内暂存，等收到 done 再交给消息卡片。
    let report: AnalysisReport | undefined
    let answer = ""
    let completed = false
    let notice = ""
    let started = false

    // 每个流事件只更新本次请求创建的助手消息，历史消息保持原样。
    function updateMessage(update: (message: ChatMessage) => ChatMessage) {
      setMessages((previous) =>
        previous.map((message) =>
          message.id === assistantId ? update(message) : message,
        ),
      )
    }

    try {
      if (!conversationId)
        conversationId = await createConversation(
          query.slice(0, 40),
          controller.signal,
        )
      controller.signal.throwIfAborted()
      started = true
      const userMessage: ChatMessage = {
        id: createMessageId(),
        type: "human",
        content: query,
      }
      setMessages((previous) => [
        ...previous,
        userMessage,
        { id: assistantId, type: "ai", content: "", state: "running" },
      ])
      setInput("")
      const response = await fetch(
        `${API_BASE_URL}/api/v1/agent/analysis/stream`,
        {
          method: "POST",
          credentials: "include",
          headers: {
            "Content-Type": "application/json",
            Accept: "text/event-stream",
          },
          body: JSON.stringify({ session_id: conversationId, query }),
          signal: controller.signal,
        },
      )
      if (!response.ok)
        throw new Error(`分析请求失败（HTTP ${response.status}）。`)

      const terminal = await readAnalysisStream(
        response,
        (event, payload) => {
          switch (event) {
            case "token": {
              const token = payload.content
              if (typeof token === "string" && token) {
                updateMessage((message) => ({
                  ...message,
                  content: (message.content + token).slice(0, MAX_ANSWER_CHARS),
                }))
              }
              break
            }
            case "tool_start":
            case "tool_end":
              updateMessage((message) => updateTool(message, event, payload))
              break
            case "plan": {
              // 计划执行模式：后端先给出计划/重规划，再逐个执行工具。
              // 只保留工具名和目的，长度截断和字段校验与工具事件保持一致。
              const rawSteps = Array.isArray(payload.steps) ? payload.steps : []
              const plan = rawSteps
                .filter(
                  (step): step is Record<string, unknown> =>
                    typeof step === "object" && step !== null,
                )
                .map((step) => ({
                  tool: String(step.tool ?? "").slice(0, 128),
                  purpose: String(step.purpose ?? "").slice(0, 200),
                }))
              updateMessage((message) => ({ ...message, plan }))
              break
            }
            case "report":
              report = parseReport(payload.report) ?? report
              break
            case "done":
              // 使用服务端确认的最终答案覆盖临时 token。结构化报告降级时展示文本。
              answer =
                typeof payload.answer === "string"
                  ? payload.answer.slice(0, MAX_ANSWER_CHARS)
                  : ""
              if (payload.structured === false) report = undefined
              break
            case "error":
              notice = "Agent 执行失败，可以重试本次分析。"
              break
          }
        },
        controller.signal,
      )
      completed = terminal === "done"
    } catch (reason) {
      if (!controller.signal.aborted) {
        notice =
          started && reason instanceof Error ? reason.message : "创建会话失败。"
      }
    } finally {
      // 主动取消优先于流的结束状态。报告虽已到达，只要完成前点击停止，就会丢弃暂存报告。
      // 提前断线没有 done，走失败分支。尚未收到 tool_end 的工具显示为未确认完成。
      const state = controller.signal.aborted
        ? "stopped"
        : completed
          ? "complete"
          : "failed"
      if (started) {
        updateMessage((message) => ({
          ...message,
          state,
          report: state === "complete" ? report : undefined,
          content: state === "complete" ? answer : "",
          notice: state === "stopped" ? "分析已停止。" : notice,
          tools: message.tools?.map((tool) =>
            tool.status === "running"
              ? { ...tool, status: "interrupted" }
              : tool,
          ),
        }))
        if (state !== "complete") setRetryQuery(query)
      } else if (notice) {
        setError(notice)
      }
      if (state === "complete") {
        setConversations((previous) => {
          const current = previous.find((item) => item.id === conversationId)
          return current
            ? [current, ...previous.filter((item) => item.id !== current.id)]
            : previous
        })
      }
      runRef.current = null
      setSending(false)
    }
  }

  const conversationBusy =
    loadingConversations || changingConversation || sending
  const composerBusy = conversationBusy || loadingMessages

  return (
    <div className="flex h-[calc(100vh-4rem)] min-h-[600px] overflow-hidden">
      {/* 左侧会话列表 */}
      <aside className="flex w-64 shrink-0 flex-col border-r">
        <div className="border-b p-4">
          <div className="flex items-center justify-between">
            <h2 className="font-semibold">经营分析</h2>
            <button
              type="button"
              onClick={() => void handleNewConversation()}
              disabled={composerBusy}
              aria-label="新建分析会话"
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
                  disabled={conversationBusy}
                  onClick={() => {
                    if (mutationRef.current || runRef.current) return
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
                  disabled={composerBusy}
                  onClick={() => void handleDeleteConversation(conv)}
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
                {/* 计划执行模式的分析计划：先展示计划，再展示工具执行过程 */}
                {message.type === "ai" &&
                  message.plan &&
                  message.plan.length > 0 && (
                    <div className="mb-3 rounded-md border border-dashed bg-muted/30 p-3 text-xs">
                      <div className="mb-1 font-medium text-muted-foreground">
                        分析计划
                      </div>
                      <ol className="list-decimal space-y-1 pl-4">
                        {message.plan.map((step, i) => (
                          <li key={i}>
                            <span className="font-mono">{step.tool}</span>
                            {step.purpose && (
                              <span className="text-muted-foreground">
                                {" "}
                                — {step.purpose}
                              </span>
                            )}
                          </li>
                        ))}
                      </ol>
                    </div>
                  )}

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
                          {t.status === "degraded" && <span>降级</span>}
                          {t.status === "interrupted" && (
                            <span>未确认完成</span>
                          )}
                          {t.status === "error" && (
                            <span className="text-destructive">失败</span>
                          )}
                        </div>
                      ))}
                    </div>
                  )}

                {message.type === "ai" &&
                  !message.report &&
                  message.content &&
                  !(
                    message.state === "running" &&
                    /^(?:\{|```)/.test(message.content.trimStart())
                  ) && (
                    <div>
                      <p className="text-xs text-muted-foreground">
                        Agent 回复 · 待核验
                      </p>
                      <p className="whitespace-pre-wrap break-words text-sm leading-relaxed">
                        {message.content}
                      </p>
                    </div>
                  )}

                {message.type === "human" && (
                  <p className="whitespace-pre-wrap break-words text-sm">
                    {message.content}
                  </p>
                )}

                {/* 结构化报告卡片 */}
                {message.report && <ReportCard report={message.report} />}

                {message.state === "running" && (
                  <span
                    role="status"
                    className="inline-flex items-center gap-1 text-sm text-muted-foreground"
                  >
                    <Loader2 size={12} className="animate-spin" />
                    分析中...
                  </span>
                )}
                {message.notice && (
                  <p role="status" className="text-sm text-muted-foreground">
                    {message.notice}
                  </p>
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

          {retryQuery && (
            <button
              type="button"
              disabled={composerBusy}
              className="rounded-md border px-3 py-1.5 text-sm hover:bg-accent"
              onClick={() => void handleSendMessage(retryQuery)}
            >
              重试分析
            </button>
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
                disabled={composerBusy}
                aria-label="经营问题"
                maxLength={2000}
                className="max-h-40 min-h-12 flex-1 resize-y bg-transparent text-sm outline-none placeholder:text-muted-foreground disabled:opacity-50"
              />
              {sending ? (
                <button
                  type="button"
                  onClick={() => runRef.current?.abort()}
                  className="inline-flex shrink-0 items-center gap-2 rounded-md bg-destructive px-4 py-2 text-sm font-medium text-destructive-foreground"
                >
                  <Square size={14} />
                  停止
                </button>
              ) : (
                <button
                  type="button"
                  onClick={() => void handleSendMessage()}
                  disabled={composerBusy || !input.trim()}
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

// 工具调用优先按 tool_call_id 对齐。缺少 ID 的旧事件以工具名归并。
// tool_end 先到时直接记下结果，随后到达的 tool_start 和重复结束事件都保留终态。
function updateTool(
  message: ChatMessage,
  event: "tool_start" | "tool_end",
  payload: Record<string, unknown>,
): ChatMessage {
  if (typeof payload.tool !== "string") return message
  const tool = payload.tool.slice(0, 128)
  const id =
    typeof payload.tool_call_id === "string"
      ? payload.tool_call_id.slice(0, 256)
      : null
  const tools = message.tools ?? []
  const index = tools.findIndex((item) =>
    id ? item.tool_call_id === id : !item.tool_call_id && item.tool === tool,
  )
  if (event === "tool_start" && index >= 0) return message
  if (event === "tool_end" && index >= 0 && tools[index].status !== "running")
    return message
  const status =
    event === "tool_start"
      ? "running"
      : payload.status === "degraded"
        ? "degraded"
        : payload.status === "error"
          ? "error"
          : "success"
  const next: ToolStatus = { tool, tool_call_id: id, status }
  return {
    ...message,
    tools:
      index >= 0
        ? tools.map((item, position) => (position === index ? next : item))
        : tools.length < 100
          ? [...tools, next]
          : tools,
  }
}
