import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useRef, useState } from "react"

import {
  CompetitorImportsService,
  type CompetitorImportReport,
} from "@/client"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Skeleton } from "@/components/ui/skeleton"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"

const OUTCOME_LABELS: Record<string, string> = {
  inserted: "已导入",
  skipped: "跳过",
  rejected: "失败",
  will_insert: "将导入",
  will_skip: "将跳过",
  will_reject: "将失败",
}

const MAX_FILE_SIZE = 2 * 1024 * 1024

function formatOutcome(outcome: string) {
  return OUTCOME_LABELS[outcome] ?? outcome
}

async function downloadTemplate() {
  const response = await fetch(
    `${import.meta.env.VITE_API_URL ?? ""}/api/v1/competitor-imports/template`,
    { credentials: "include" },
  )
  if (!response.ok) throw new Error("模板下载失败")
  const blob = await response.blob()
  const url = URL.createObjectURL(blob)
  const a = document.createElement("a")
  a.href = url
  a.download = "competitor_import_template.csv"
  a.click()
  URL.revokeObjectURL(url)
}

interface CsvImportDialogProps {
  competitorId: string
  competitorName: string
  open: boolean
  onOpenChange: (open: boolean) => void
}

export function CsvImportDialog({
  competitorId,
  competitorName,
  open,
  onOpenChange,
}: CsvImportDialogProps) {
  const [file, setFile] = useState<File | null>(null)
  const [preview, setPreview] = useState<CompetitorImportReport | null>(null)
  const [importResult, setImportResult] = useState<CompetitorImportReport | null>(
    null,
  )
  const [fileError, setFileError] = useState<string | null>(null)
  const fileInputRef = useRef<HTMLInputElement>(null)
  const queryClient = useQueryClient()

  const batchesQuery = useQuery({
    queryKey: ["competitor-import-batches", competitorId],
    queryFn: async () =>
      (
        await CompetitorImportsService.importsReadImportBatches({
          query: { competitor_id: competitorId, limit: 10 },
        })
      ).data,
    enabled: open,
  })

  const previewMutation = useMutation({
    mutationFn: async (f: File) =>
      (
        await CompetitorImportsService.importsPreviewImport({
          body: { competitor_id: competitorId, file: f },
        })
      ).data,
    onSuccess: (report) => {
      setPreview(report)
    },
  })

  const importMutation = useMutation({
    mutationFn: async (f: File) =>
      (
        await CompetitorImportsService.importsImportCsv({
          body: { competitor_id: competitorId, file: f },
        })
      ).data,
    onSuccess: (report) => {
      setImportResult(report)
      setPreview(null)
      queryClient.invalidateQueries({
        queryKey: ["competitor-import-batches", competitorId],
      })
      queryClient.invalidateQueries({ queryKey: ["competitor-products"] })
      queryClient.invalidateQueries({ queryKey: ["competitors"] })
    },
  })

  function reset() {
    setFile(null)
    setPreview(null)
    setImportResult(null)
    setFileError(null)
    if (fileInputRef.current) fileInputRef.current.value = ""
  }

  function handleFileChange(e: React.ChangeEvent<HTMLInputElement>) {
    const f = e.target.files?.[0] ?? null
    setPreview(null)
    setImportResult(null)
    if (f && f.size > MAX_FILE_SIZE) {
      setFileError("文件超过 2MB 上限")
      setFile(null)
      return
    }
    setFileError(null)
    setFile(f)
  }

  const report = importResult ?? preview
  const rejectedRows = (report?.rows ?? []).filter(
    (r) => r.errors && r.errors.length > 0,
  )

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next) reset()
        onOpenChange(next)
      }}
    >
      <DialogContent className="max-w-2xl max-h-[85vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>CSV 导入 · {competitorName}</DialogTitle>
          <DialogDescription>
            下载模板填写竞品价格快照后上传。单文件不超过 2MB / 1000 行。
          </DialogDescription>
        </DialogHeader>

        <div className="flex items-center gap-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => downloadTemplate()}
          >
            下载模板
          </Button>
          <Input
            ref={fileInputRef}
            type="file"
            accept=".csv"
            className="h-8 flex-1 text-xs"
            onChange={handleFileChange}
          />
          <Button
            type="button"
            size="sm"
            disabled={!file || previewMutation.isPending}
            onClick={() => file && previewMutation.mutate(file)}
          >
            {previewMutation.isPending ? "校验中…" : "预检"}
          </Button>
        </div>
        {fileError && (
          <p className="text-sm text-destructive">{fileError}</p>
        )}
        {previewMutation.isError && (
          <p className="text-sm text-destructive">
            预检失败：{(previewMutation.error as Error).message}
          </p>
        )}

        {report && (
          <div className="space-y-3">
            <div className="flex flex-wrap gap-2 text-sm">
              <span>总行数: {report.total_rows ?? 0}</span>
              <span>有效: {report.valid_rows ?? 0}</span>
              <span>失败: {report.rejected_rows ?? 0}</span>
              {importResult && (
                <>
                  <span>已导入: {importResult.inserted ?? 0}</span>
                  <span>跳过: {importResult.skipped ?? 0}</span>
                </>
              )}
            </div>
            {rejectedRows.length > 0 && (
              <div className="rounded-md border max-h-48 overflow-y-auto">
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>行号</TableHead>
                      <TableHead>结果</TableHead>
                      <TableHead>错误</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {rejectedRows.map((r) => (
                      <TableRow key={r.row_number}>
                        <TableCell>{r.row_number}</TableCell>
                        <TableCell>{formatOutcome(r.outcome)}</TableCell>
                        <TableCell className="text-destructive">
                          {(r.errors ?? []).join("；")}
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </div>
            )}
            {preview && (
              <Button
                type="button"
                disabled={importMutation.isPending}
                onClick={() => file && importMutation.mutate(file)}
              >
                {importMutation.isPending
                  ? "导入中…"
                  : `确认导入 ${report.valid_rows ?? 0} 行`}
              </Button>
            )}
            {importResult && (
              <p className="text-sm text-muted-foreground">
                导入完成，批次 ID: {importResult.batch_id ?? "-"}
              </p>
            )}
          </div>
        )}

        <div className="space-y-2">
          <h4 className="text-sm font-medium">导入历史</h4>
          {batchesQuery.isLoading ? (
            <Skeleton className="h-16 w-full" />
          ) : batchesQuery.data && batchesQuery.data.data.length > 0 ? (
            <div className="rounded-md border max-h-40 overflow-y-auto">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>文件名</TableHead>
                    <TableHead>导入/跳过/失败</TableHead>
                    <TableHead>时间</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {batchesQuery.data.data.map((b) => (
                    <TableRow key={b.id}>
                      <TableCell className="max-w-40 truncate">
                        {b.filename}
                      </TableCell>
                      <TableCell>
                        {b.inserted}/{b.skipped}/{b.rejected}
                      </TableCell>
                      <TableCell className="text-xs">
                        {new Date(b.created_at).toLocaleString()}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          ) : (
            <p className="text-sm text-muted-foreground">暂无导入历史</p>
          )}
        </div>
      </DialogContent>
    </Dialog>
  )
}
