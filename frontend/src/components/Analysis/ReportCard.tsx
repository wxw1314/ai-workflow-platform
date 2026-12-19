import { BarChart3, ChevronDown, ChevronUp } from "lucide-react"
import { useState } from "react"
import { z } from "zod"

const nullableText = z.string().nullable()

const evidenceItem = z.object({
  id: z.string(),
  metric: nullableText,
  subject_id: nullableText,
  definition: nullableText,
  value: nullableText,
  unit: nullableText,
  currency: nullableText,
  period: z.object({ start: z.string(), end: z.string() }).nullable(),
  source: z
    .object({
      kind: z.enum(["sales_orders", "competitor_snapshot", "rag_chunk"]),
      snapshot_id: z.string().optional(),
      document_id: z.string().optional(),
      chunk_id: z.string().optional(),
    })
    .nullable(),
  collected_at: nullableText,
  status: z.enum(["available", "partial", "stale", "conflict", "unavailable"]),
  limitations: z.array(z.string()).max(20),
})

const analysisReport = z.object({
  query: z.string(),
  status: z.enum(["complete", "partial", "degraded"]),
  conclusion: z.string(),
  metrics: z
    .array(
      z.object({
        name: z.string(),
        label: nullableText,
        value: nullableText,
        unit: nullableText,
        currency: nullableText,
        evidence_id: nullableText.optional(),
      }),
    )
    .max(50),
  sections: z
    .array(
      z.object({
        kind: z.enum([
          "conclusion",
          "inference",
          "recommendation",
          "limitation",
        ]),
        text: z.string(),
        evidence_ids: z.array(z.string()).max(20),
      }),
    )
    .max(50),
  evidence_bundle: z
    .object({
      items: z.array(evidenceItem).max(200),
      limitations: z.array(z.string()).max(20),
    })
    .nullable()
    .optional(),
})

export type AnalysisReport = z.infer<typeof analysisReport>
type EvidenceItem = z.infer<typeof evidenceItem>

// 实时 report 事件和历史消息经过同一个类型校验。可选证据包兼容没有结构化证据的历史报告。
export function parseReport(value: unknown): AnalysisReport | undefined {
  const result = analysisReport.safeParse(value)
  return result.success ? result.data : undefined
}

export function ReportCard({ report }: { report: AnalysisReport }) {
  const [expanded, setExpanded] = useState(true)
  const evidence = report.evidence_bundle?.items ?? []
  // 后端已核对模型指标的数值，这里再确认引用、口径标识、单位和币种能对应到可用证据。
  // 指标卡最终显示证据项里的 value。过期或冲突的观测仍可在来源区查看。
  const metrics = report.metrics.filter((metric) =>
    evidence.some(
      (item) =>
        item.id === metric.evidence_id &&
        item.metric === metric.name &&
        (item.status === "available" || item.status === "partial") &&
        item.value !== null &&
        metric.value !== null &&
        item.unit === metric.unit &&
        item.currency === metric.currency,
    ),
  )
  const evidenceLabels = new Map(
    evidence.map((item, i) => [item.id, `证据 ${i + 1}`]),
  )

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
        aria-expanded={expanded}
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
          <p className="text-xs font-medium text-muted-foreground">
            Agent 结论 · 待核验
          </p>
          <p className="mt-1 whitespace-pre-wrap break-words font-medium text-foreground">
            {report.conclusion}
          </p>

          {/* 关键指标 */}
          {metrics.length > 0 && (
            <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-3">
              {metrics.map((m) => (
                <div
                  key={m.name}
                  className="rounded-md border bg-background px-3 py-2"
                >
                  <p className="text-xs text-muted-foreground">
                    {metricLabels[m.name] ?? m.name}
                  </p>
                  <p className="mt-0.5 font-tabular-nums font-medium">
                    {evidence.find((item) => item.id === m.evidence_id)
                      ?.value ?? "—"}
                    {m.unit === "money" && m.currency
                      ? ` ${m.currency}`
                      : m.unit && m.unit !== "money"
                        ? ` ${m.unit}`
                        : ""}
                  </p>
                  <p className="text-xs text-muted-foreground">
                    {m.evidence_id ? evidenceLabels.get(m.evidence_id) : null}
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
                  <span className="whitespace-pre-wrap break-words">
                    {s.text}
                  </span>
                  {s.evidence_ids.some((id) => evidenceLabels.has(id)) && (
                    <span className="ml-2">
                      {s.evidence_ids
                        .flatMap((id) => evidenceLabels.get(id) ?? [])
                        .join("、")}
                    </span>
                  )}
                </div>
              ))}
            </div>
          )}
          {evidence.length ? (
            <div className="mt-4 space-y-2">
              <h3 className="font-medium">证据来源</h3>
              {evidence.map((item) => (
                <EvidenceDetails
                  key={item.id}
                  item={item}
                  label={evidenceLabels.get(item.id)}
                />
              ))}
              {report.evidence_bundle?.limitations.map((text, index) => (
                <p key={index} className="text-xs text-muted-foreground">
                  {text}
                </p>
              ))}
            </div>
          ) : (
            <p className="mt-3 text-xs text-muted-foreground">
              本次报告没有可核验的工具证据。
            </p>
          )}
        </div>
      )}
    </div>
  )
}

const sourceLabels = {
  sales_orders: "销售订单聚合",
  competitor_snapshot: "竞品价格快照",
  rag_chunk: "知识库分块",
}

const statusLabels: Record<string, string> = {
  available: "可用",
  partial: "部分可用",
  stale: "已过期",
  conflict: "来源冲突",
  unavailable: "不可用",
}

const metricLabels: Record<string, string> = {
  total_revenue: "净销售额",
  total_units_sold: "净销量",
  order_count: "订单数",
  competitor_price: "竞品观测价",
}

// 报告载荷已经携带来源、时段和采集时间，展开 details 时无需再请求接口。
// 时段起止相同表示单点观测，其余时段按左闭右开显示。缺失字段会省略。
function EvidenceDetails({
  item,
  label,
}: {
  item: EvidenceItem
  label?: string
}) {
  const source = item.source
  const rows = [
    ["指标", item.metric && (metricLabels[item.metric] ?? item.metric)],
    ["业务对象 ID", item.subject_id],
    ["口径", item.definition],
    [
      "数值",
      item.value === null
        ? null
        : [item.value, item.currency ?? item.unit].filter(Boolean).join(" "),
    ],
    [
      "数据时段",
      item.period &&
        (item.period.start === item.period.end
          ? item.period.start
          : `${item.period.start} 至 ${item.period.end}（不含结束）`),
    ],
    ["采集时间", item.collected_at],
    ["快照 ID", source?.snapshot_id],
    ["文档 ID", source?.document_id],
    ["分块 ID", source?.chunk_id],
  ]
  return (
    <details className="rounded-md border bg-background px-3 py-2 text-xs">
      <summary className="cursor-pointer font-medium">
        {label} · {source ? sourceLabels[source.kind] : "来源缺失"} ·{" "}
        {statusLabels[item.status] ?? item.status}
      </summary>
      <dl className="mt-2 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1">
        {rows
          .filter(([, value]) => value)
          .map(([name, value]) => (
            <div className="contents" key={name}>
              <dt className="text-muted-foreground">{name}</dt>
              <dd className="break-words">{value}</dd>
            </div>
          ))}
      </dl>
      {item.limitations.map((text, index) => (
        <p key={index} className="mt-1 text-muted-foreground">
          {text}
        </p>
      ))}
    </details>
  )
}
