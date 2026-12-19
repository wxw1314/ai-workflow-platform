import { createFileRoute } from "@tanstack/react-router"
import { isAxiosError } from "axios"
import {
  BarChart3,
  Bot,
  CheckCircle,
  Loader2,
  MessageSquare,
  Pencil,
  Plus,
  Send,
  Square,
  Trash2,
  User,
  Wrench,
} from "lucide-react"
import { useCallback, useEffect, useRef, useState } from "react"
import type {
  AnalysisConversationPublic,
  CompetitorProductPublic,
  CompetitorPublic,
  ProductPublic,
} from "@/client"
import {
  AnalysisAgentService,
  CompetitorProductsService,
  CompetitorsService,
  ProductsService,
} from "@/client"
import {
  type AnalysisReport,
  parseReport,
  ReportCard,
} from "@/components/Analysis/ReportCard"
import { readAnalysisStream } from "@/components/Analysis/stream"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"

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

type ConversationView = {
  historyLoaded: boolean
  messages: ChatMessage[]
  error: string
  retryQuery: string | null
  sending: boolean
}
const emptyView = (): ConversationView => ({
  historyLoaded: false,
  messages: [],
  error: "",
  retryQuery: null,
  sending: false,
})

function AnalysisPage() {
  const [conversations, setConversations] = useState<
    AnalysisConversationPublic[]
  >([])
  const [activeConversationId, setActiveConversationId] = useState<
    string | null
  >(null)
  const viewsRef = useRef<Record<string, ConversationView>>({})
  const [views, setViews] = useState<Record<string, ConversationView>>({})
  const updateView = useCallback(
    (id: string, update: (view: ConversationView) => ConversationView) => {
      const next = {
        ...viewsRef.current,
        [id]: update(viewsRef.current[id] ?? emptyView()),
      }
      viewsRef.current = next
      setViews(next)
    },
    [],
  )
  const { messages, error, retryQuery, sending } =
    views[activeConversationId ?? ""] ?? emptyView()
  function setError(error: string) {
    updateView(activeConversationId ?? "", (view) => ({ ...view, error }))
  }
  const [input, setInput] = useState("")
  const [loadingConversations, setLoadingConversations] = useState(true)
  const [loadingMessages, setLoadingMessages] = useState(false)
  const [changingConversation, setChangingConversation] = useState(false)

  // 新建会话弹框：绑定对象可选（自由商品 / 竞品 / 不选）。
  const [createOpen, setCreateOpen] = useState(false)
  const [createTitle, setCreateTitle] = useState("")
  const [targetType, setTargetType] = useState<
    "product" | "competitor" | "none"
  >("none")
  const [productQuery, setProductQuery] = useState("")
  const [productOptions, setProductOptions] = useState<ProductPublic[]>([])
  const [selectedProduct, setSelectedProduct] = useState<ProductPublic | null>(
    null,
  )
  const [competitors, setCompetitors] = useState<CompetitorPublic[]>([])
  const [selectedCompetitorId, setSelectedCompetitorId] = useState("")
  const [competitorProducts, setCompetitorProducts] = useState<
    CompetitorProductPublic[]
  >([])
  const [selectedCompetitorProduct, setSelectedCompetitorProduct] =
    useState<CompetitorProductPublic | null>(null)
  const [createBusy, setCreateBusy] = useState(false)
  const [createError, setCreateError] = useState("")
  const [pendingSendQuery, setPendingSendQuery] = useState<string | null>(null)
  const autoTitleRef = useRef("")

  function applyTargetTitle(name?: string) {
    setCreateTitle((previous) => {
      const trimmed = previous.trim()
      if (name) return `${name}的分析`
      return !trimmed || trimmed === autoTitleRef.current ? "" : previous
    })
    autoTitleRef.current = name ? `${name}的分析` : ""
  }

  // 重命名弹框
  const [renameTarget, setRenameTarget] =
    useState<AnalysisConversationPublic | null>(null)
  const [renameTitle, setRenameTitle] = useState("")
  const [renameBusy, setRenameBusy] = useState(false)

  // 分别持有当前 SSE 请求和历史请求的控制器。ref 在事件处理时立即更新，
  // 可以在 React 下一次渲染前拦住重复发送，也可以在切换会话时取消旧历史请求。
  const runsRef = useRef(new Map<string, AbortController>())
  const historyRef = useRef<AbortController | null>(null)
  const mutationRef = useRef(false)
  const messagesEndRef = useRef<HTMLDivElement | null>(null)

  const selectConversation = useCallback((id: string | null) => {
    // 分析状态保留在各会话中，切换只重置输入。
    setActiveConversationId(id)
    setInput("")
    if (id) sessionStorage.setItem(SESSION_KEY, id)
    else sessionStorage.removeItem(SESSION_KEY)
  }, [])

  const loadMessages = useCallback(
    async (id: string) => {
      historyRef.current?.abort()
      const controller = new AbortController()
      historyRef.current = controller
      selectConversation(id)
      // 本页已有消息（包括后台接收中的流）时直接恢复，避免历史覆盖实时结果。
      if (viewsRef.current[id]?.historyLoaded || runsRef.current.has(id)) {
        historyRef.current = null
        setLoadingMessages(false)
        return
      }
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
        updateView(id, (view) => ({
          ...view,
          historyLoaded: true,
          error: "",
          retryQuery: null,
          messages: items.map((item, index) => ({
            id: `${id}-${index}`,
            type: item.type,
            content: item.content.slice(0, MAX_ANSWER_CHARS),
            report: parseReport(item.report),
          })),
        }))
        const last = items[items.length - 1]
        // 最后的用户问题尚无已保存的助手回复，刷新后仍可用该问题发起重试。
        if (last?.type === "human") {
          updateView(id, (view) => ({
            ...view,
            retryQuery: last.content,
            error: "这条问题还没有已保存的分析结果。",
          }))
        }
      } catch {
        if (!controller.signal.aborted)
          updateView(id, (view) => ({ ...view, error: "加载历史消息失败。" }))
      } finally {
        // 旧请求的收尾不能清空新请求的控制器，也不能提前结束新会话的加载状态。
        if (historyRef.current === controller) {
          historyRef.current = null
          setLoadingMessages(false)
        }
      }
    },
    [selectConversation, updateView],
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
        if (!controller.signal.aborted)
          updateView("", (view) => ({ ...view, error: "加载会话列表失败。" }))
      } finally {
        if (!controller.signal.aborted) setLoadingConversations(false)
      }
    }
    void loadConversations()
    return () => {
      controller.abort()
      runsRef.current.forEach((controller) => {
        controller.abort()
      })
      historyRef.current?.abort()
      historyRef.current = null
    }
  }, [loadMessages, updateView])

  useEffect(() => {
    if (messages.length === 0) return
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth", block: "end" })
  }, [messages])

  async function createConversation(
    title: string,
    signal?: AbortSignal,
    target?: { kind: "product" | "competitor_product"; id: string } | null,
  ) {
    const result = await AnalysisAgentService.agentCreateAnalysisConversation({
      body: {
        title,
        target_kind: target?.kind ?? null,
        target_id: target?.id ?? null,
      },
      signal,
    })
    signal?.throwIfAborted()
    const conversation = result.data
    if (!conversation) throw new Error("创建会话失败。")
    setConversations((previous) => [conversation, ...previous])
    selectConversation(conversation.id)
    return conversation.id
  }

  function openCreateDialog(initialTitle = "") {
    if (mutationRef.current || historyRef.current) return
    setCreateError("")
    setCreateTitle(initialTitle)
    setTargetType("none")
    setProductQuery("")
    setProductOptions([])
    setSelectedProduct(null)
    setCompetitors([])
    setSelectedCompetitorId("")
    setCompetitorProducts([])
    setSelectedCompetitorProduct(null)
    setPendingSendQuery(null)
    setCreateOpen(true)
  }

  function handleNewConversation() {
    openCreateDialog()
  }

  const selectedTarget: {
    kind: "product" | "competitor_product"
    id: string
  } | null =
    targetType === "product" && selectedProduct
      ? { kind: "product", id: selectedProduct.id }
      : targetType === "competitor" && selectedCompetitorProduct
        ? { kind: "competitor_product", id: selectedCompetitorProduct.id }
        : null
  const targetUnresolved =
    (targetType === "product" && !selectedProduct) ||
    (targetType === "competitor" && !selectedCompetitorProduct)

  async function handleCreateConfirm() {
    const title = createTitle.trim()
    if (!title || targetUnresolved || createBusy) return
    mutationRef.current = true
    setCreateBusy(true)
    setCreateError("")
    setChangingConversation(true)
    let conversationId: string | null = null
    try {
      conversationId = await createConversation(
        title,
        undefined,
        selectedTarget,
      )
      setCreateOpen(false)
    } catch (reason) {
      const unavailable =
        isAxiosError<{ detail?: unknown }>(reason) &&
        reason.response?.status === 422 &&
        reason.response.data.detail === "target not found"
      setCreateError(
        unavailable
          ? "所选分析对象不存在或当前账号无权访问，请重新选择。"
          : "创建会话失败，请稍后重试。",
      )
    } finally {
      mutationRef.current = false
      setCreateBusy(false)
      setChangingConversation(false)
    }
    const pendingQuery = pendingSendQuery
    setPendingSendQuery(null)
    if (conversationId && pendingQuery) {
      void handleSendMessage(pendingQuery, conversationId)
    }
  }

  async function handleRenameConfirm() {
    const title = renameTitle.trim()
    if (!renameTarget || !title || renameBusy) return
    mutationRef.current = true
    setRenameBusy(true)
    setChangingConversation(true)
    try {
      const result = await AnalysisAgentService.agentUpdateAnalysisConversation(
        {
          path: { conversation_id: renameTarget.id },
          body: { title },
        },
      )
      const updated = result.data
      if (!updated) throw new Error("重命名失败。")
      setConversations((previous) =>
        previous.map((item) => (item.id === updated.id ? updated : item)),
      )
      setRenameTarget(null)
    } catch {
      setError("重命名会话失败。")
    } finally {
      mutationRef.current = false
      setRenameBusy(false)
      setChangingConversation(false)
    }
  }

  // 自由商品：按标题或 SKU 搜索；标题按子串匹配，SKU 为精确匹配，两路结果按 ID 去重。
  useEffect(() => {
    if (!createOpen || targetType !== "product") return
    const controller = new AbortController()
    const keyword = productQuery.trim()
    const timer = window.setTimeout(() => {
      const requests: Promise<{ data?: { data: ProductPublic[] } }>[] = [
        ProductsService.listProducts({
          query: { limit: keyword ? 20 : 100, title: keyword || undefined },
          signal: controller.signal,
        }),
      ]
      if (keyword) {
        requests.push(
          ProductsService.listProducts({
            query: { limit: 20, sku: keyword },
            signal: controller.signal,
          }),
        )
      }
      Promise.all(requests)
        .then((results) => {
          if (controller.signal.aborted) return
          const merged = new Map<string, ProductPublic>()
          for (const result of results) {
            for (const item of result.data?.data ?? []) {
              merged.set(item.id, item)
            }
          }
          setProductOptions([...merged.values()])
        })
        .catch(() => {
          if (!controller.signal.aborted) setProductOptions([])
        })
    }, 250)
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [createOpen, targetType, productQuery])

  useEffect(() => {
    if (!createOpen || targetType !== "competitor" || competitors.length > 0)
      return
    const controller = new AbortController()
    CompetitorsService.listCompetitors({
      query: { limit: 100, status: "active" },
      signal: controller.signal,
    })
      .then((result) => {
        if (!controller.signal.aborted) {
          setCompetitors(result.data?.data ?? [])
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) setCompetitors([])
      })
    return () => controller.abort()
  }, [createOpen, targetType, competitors.length])

  useEffect(() => {
    if (!createOpen || targetType !== "competitor" || !selectedCompetitorId) {
      setCompetitorProducts([])
      return
    }
    const controller = new AbortController()
    CompetitorProductsService.productsListCompetitorProducts({
      query: {
        competitor_id: selectedCompetitorId,
        status: "active",
        limit: 100,
      },
      signal: controller.signal,
    })
      .then((result) => {
        if (!controller.signal.aborted) {
          setCompetitorProducts(result.data?.data ?? [])
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) setCompetitorProducts([])
      })
    return () => controller.abort()
  }, [createOpen, targetType, selectedCompetitorId])

  async function handleDeleteConversation(conv: AnalysisConversationPublic) {
    if (
      mutationRef.current ||
      runsRef.current.has(conv.id) ||
      historyRef.current
    )
      return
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
  async function handleSendMessage(
    rawQuery = input,
    presetConversationId?: string,
  ) {
    const query = rawQuery.trim()
    if (
      !query ||
      runsRef.current.has(presetConversationId ?? activeConversationId ?? "") ||
      historyRef.current ||
      mutationRef.current ||
      loadingConversations ||
      [...query].length > 2000
    )
      return
    const conversationId = presetConversationId ?? activeConversationId
    if (!conversationId) {
      // 无活动会话时先让用户命名并可选绑定对象，确认后再创建会话并发送。
      openCreateDialog(query.slice(0, 40))
      setPendingSendQuery(query)
      return
    }
    const controller = new AbortController()
    runsRef.current.set(conversationId, controller)
    // 此闭包始终写入发起请求的会话，切换页面不会改变事件归属。
    const id = conversationId
    function setMessages(update: (messages: ChatMessage[]) => ChatMessage[]) {
      updateView(id, (view) => ({ ...view, messages: update(view.messages) }))
    }
    function setError(error: string) {
      updateView(id, (view) => ({ ...view, error }))
    }
    function setRetryQuery(retryQuery: string | null) {
      updateView(id, (view) => ({ ...view, retryQuery }))
    }
    updateView(id, (view) => ({
      ...view,
      sending: true,
      historyLoaded: true,
      error: "",
      retryQuery: null,
    }))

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
      runsRef.current.delete(id)
      updateView(id, (view) => ({ ...view, sending: false }))
    }
  }

  const conversationBusy = loadingConversations || changingConversation
  const composerBusy = conversationBusy || loadingMessages || sending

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
              disabled={conversationBusy || loadingMessages}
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
                    if (mutationRef.current) return
                    void loadMessages(conv.id)
                  }}
                  className="flex min-w-0 flex-1 items-center gap-2 text-left"
                >
                  <MessageSquare
                    size={14}
                    className="shrink-0 text-muted-foreground"
                  />
                  <span className="truncate">{conv.title}</span>
                  {views[conv.id]?.sending && (
                    <Loader2
                      size={12}
                      className="shrink-0 animate-spin"
                      aria-label="分析中"
                    />
                  )}
                </button>
                <button
                  type="button"
                  aria-label="重命名会话"
                  disabled={conversationBusy}
                  onClick={() => {
                    setRenameTarget(conv)
                    setRenameTitle(conv.title ?? "")
                  }}
                  className="shrink-0 rounded p-1 opacity-0 hover:bg-accent group-hover:opacity-100"
                >
                  <Pencil size={13} />
                </button>
                <button
                  type="button"
                  aria-label="删除会话"
                  disabled={conversationBusy || !!views[conv.id]?.sending}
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
                  onClick={() =>
                    activeConversationId &&
                    runsRef.current.get(activeConversationId)?.abort()
                  }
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

      {/* 新建会话弹框：选择会话标题与绑定对象 */}
      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent className="sm:max-w-lg">
          <DialogHeader>
            <DialogTitle>新建分析会话</DialogTitle>
            <DialogDescription>
              可以绑定一个自由商品或竞品，让分析围绕该对象展开；也可以不选，直接做全局问题分析。
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-4">
            <div className="space-y-2">
              <Label>分析对象</Label>
              <div className="flex gap-2">
                {(
                  [
                    ["product", "自由商品"],
                    ["competitor", "竞品"],
                    ["none", "不选"],
                  ] as const
                ).map(([value, label]) => (
                  <button
                    key={value}
                    type="button"
                    onClick={() => {
                      setTargetType(value)
                      setSelectedProduct(null)
                      setSelectedCompetitorId("")
                      setCompetitorProducts([])
                      setSelectedCompetitorProduct(null)
                      applyTargetTitle(undefined)
                    }}
                    className={`rounded-md border px-3 py-1.5 text-sm ${
                      targetType === value
                        ? "border-primary bg-primary/10 font-medium"
                        : "hover:bg-accent"
                    }`}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>

            {targetType === "product" && (
              <div className="space-y-2">
                <Label htmlFor="analysis-product-search">
                  搜索商品（标题或 SKU）
                </Label>
                <Input
                  id="analysis-product-search"
                  value={productQuery}
                  onChange={(e) => setProductQuery(e.target.value)}
                  placeholder="输入商品标题或 SKU"
                />
                <div className="max-h-40 overflow-y-auto rounded-md border">
                  {productOptions.length === 0 ? (
                    <p className="p-3 text-sm text-muted-foreground">
                      没有匹配的商品。
                    </p>
                  ) : (
                    productOptions.map((product) => (
                      <button
                        key={product.id}
                        type="button"
                        onClick={() => {
                          setSelectedProduct(product)
                          applyTargetTitle(product.title)
                        }}
                        className={`flex w-full items-center justify-between gap-2 border-b px-3 py-2 text-left text-sm last:border-b-0 hover:bg-accent ${
                          selectedProduct?.id === product.id
                            ? "bg-accent font-medium"
                            : ""
                        }`}
                      >
                        <span className="truncate">{product.title}</span>
                        <span className="shrink-0 font-mono text-xs text-muted-foreground">
                          {product.sku}
                        </span>
                      </button>
                    ))
                  )}
                </div>
                {selectedProduct && (
                  <p className="text-xs text-muted-foreground">
                    已选择：{selectedProduct.title}（SKU：{selectedProduct.sku}
                    ）
                  </p>
                )}
              </div>
            )}

            {targetType === "competitor" && (
              <div className="space-y-2">
                <Label>竞品</Label>
                <Select
                  value={selectedCompetitorId}
                  onValueChange={(value) => {
                    setSelectedCompetitorId(value)
                    setSelectedCompetitorProduct(null)
                    applyTargetTitle(undefined)
                  }}
                >
                  <SelectTrigger>
                    <SelectValue placeholder="选择竞品" />
                  </SelectTrigger>
                  <SelectContent>
                    {competitors.map((competitor) => (
                      <SelectItem key={competitor.id} value={competitor.id}>
                        {competitor.name}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                {selectedCompetitorId && (
                  <div className="max-h-40 overflow-y-auto rounded-md border">
                    {competitorProducts.length === 0 ? (
                      <p className="p-3 text-sm text-muted-foreground">
                        该竞品下没有可用商品。
                      </p>
                    ) : (
                      competitorProducts.map((product) => (
                        <button
                          key={product.id}
                          type="button"
                          onClick={() => {
                            setSelectedCompetitorProduct(product)
                            applyTargetTitle(product.display_name)
                          }}
                          className={`flex w-full items-center gap-2 border-b px-3 py-2 text-left text-sm last:border-b-0 hover:bg-accent ${
                            selectedCompetitorProduct?.id === product.id
                              ? "bg-accent font-medium"
                              : ""
                          }`}
                        >
                          <span className="truncate">
                            {product.display_name}
                          </span>
                        </button>
                      ))
                    )}
                  </div>
                )}
                {selectedCompetitorProduct && (
                  <p className="text-xs text-muted-foreground">
                    已选择：{selectedCompetitorProduct.display_name}
                  </p>
                )}
              </div>
            )}

            <div className="space-y-2">
              <Label htmlFor="analysis-create-title">会话标题</Label>
              <Input
                id="analysis-create-title"
                value={createTitle}
                onChange={(e) => setCreateTitle(e.target.value)}
                maxLength={255}
                placeholder={
                  targetType === "none"
                    ? "请输入会话标题"
                    : "选择分析对象后自动填充"
                }
              />
            </div>
          </div>
          {createError && (
            <p role="alert" className="text-sm text-destructive">
              {createError}
            </p>
          )}
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              onClick={() => setCreateOpen(false)}
              disabled={createBusy}
            >
              取消
            </Button>
            <Button
              type="button"
              onClick={() => void handleCreateConfirm()}
              disabled={
                createBusy ||
                !createTitle.trim() ||
                targetUnresolved ||
                conversationBusy
              }
            >
              {createBusy ? "创建中..." : "确认"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 重命名会话弹框 */}
      <Dialog
        open={renameTarget !== null}
        onOpenChange={(open) => {
          if (!open) setRenameTarget(null)
        }}
      >
        <DialogContent className="sm:max-w-sm">
          <DialogHeader>
            <DialogTitle>重命名会话</DialogTitle>
            <DialogDescription>输入新的会话标题。</DialogDescription>
          </DialogHeader>
          <div className="space-y-2">
            <Label htmlFor="analysis-rename-title">会话标题</Label>
            <Input
              id="analysis-rename-title"
              value={renameTitle}
              onChange={(e) => setRenameTitle(e.target.value)}
              maxLength={255}
              placeholder="请输入会话标题"
            />
          </div>
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              onClick={() => setRenameTarget(null)}
              disabled={renameBusy}
            >
              取消
            </Button>
            <Button
              type="button"
              onClick={() => void handleRenameConfirm()}
              disabled={renameBusy || !renameTitle.trim()}
            >
              {renameBusy ? "保存中..." : "确认"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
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
