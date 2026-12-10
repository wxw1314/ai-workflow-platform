import { useId, useState } from "react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"

export type DateRange = { date_from: string; date_to: string }

const DAY_MS = 86_400_000
const MIN_DATE = "0001-01-02"
const MAX_DATE = "9999-12-30"

export function recentDateRange(): DateRange {
  const today = Date.now()
  return {
    date_from: new Date(today - 29 * DAY_MS).toISOString().slice(0, 10),
    date_to: new Date(today).toISOString().slice(0, 10),
  }
}

export function toUtcWindow(range: DateRange) {
  return {
    start: `${range.date_from}T00:00:00Z`,
    end: new Date(Date.parse(range.date_to) + DAY_MS).toISOString(),
  }
}

export function ProductDateRange({
  label,
  range,
  onApply,
}: {
  label: string
  range: DateRange
  onApply: (range: DateRange) => void
}) {
  const [draft, setDraft] = useState(range)
  const [error, setError] = useState<string>()
  const startId = useId()
  const endId = useId()

  return (
    <form
      className="space-y-2"
      noValidate
      onSubmit={(event) => {
        event.preventDefault()
        const { date_from, date_to } = draft
        const days = (Date.parse(date_to) - Date.parse(date_from)) / DAY_MS + 1
        if (
          !/^\d{4}-\d{2}-\d{2}$/.test(date_from) ||
          !/^\d{4}-\d{2}-\d{2}$/.test(date_to) ||
          date_from < MIN_DATE ||
          date_to > MAX_DATE ||
          !Number.isFinite(days) ||
          days < 1
        ) {
          setError("请选择有效日期，结束日期须在开始日期当天或之后")
        } else if (days > 366) {
          setError("日期范围最多 366 天")
        } else {
          setError(undefined)
          onApply(draft)
        }
      }}
    >
      <div className="flex flex-wrap items-end gap-3">
        <label className="space-y-1 text-sm" htmlFor={startId}>
          <span className="block">{label}开始日期</span>
          <Input
            id={startId}
            type="date"
            min={MIN_DATE}
            max={MAX_DATE}
            value={draft.date_from}
            onChange={(event) =>
              setDraft({ ...draft, date_from: event.target.value })
            }
          />
        </label>
        <label className="space-y-1 text-sm" htmlFor={endId}>
          <span className="block">{label}结束日期</span>
          <Input
            id={endId}
            type="date"
            min={MIN_DATE}
            max={MAX_DATE}
            value={draft.date_to}
            onChange={(event) =>
              setDraft({ ...draft, date_to: event.target.value })
            }
          />
        </label>
        <Button type="submit" variant="outline">
          查询{label}
        </Button>
      </div>
      {error && (
        <p className="text-sm text-destructive" role="alert">
          {error}
        </p>
      )}
      <p className="text-sm text-muted-foreground">
        当前范围 {range.date_from} 至 {range.date_to}
      </p>
    </form>
  )
}
