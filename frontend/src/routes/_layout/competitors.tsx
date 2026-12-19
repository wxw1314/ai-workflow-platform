import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { createFileRoute } from "@tanstack/react-router"
import { ChevronDown, ChevronRight, Pencil, Plus, Trash2 } from "lucide-react"
import { useState } from "react"
import {
  CompetitorProductsService,
  CompetitorsService,
  type CompetitorCreate,
  type CompetitorProductCreate,
  type CompetitorProductPublic,
  type CompetitorPublic,
  type CompetitorUpdate,
  type Platform,
} from "@/client"
import { CsvImportDialog } from "@/components/Competitors/CsvImportDialog"
import { PriceHistoryChart } from "@/components/Competitors/PriceHistoryChart"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import {
  Dialog,
  DialogContent,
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
import { Separator } from "@/components/ui/separator"
import { Skeleton } from "@/components/ui/skeleton"

export const Route = createFileRoute("/_layout/competitors")({
  component: CompetitorsPage,
})

const PLATFORM_LABELS: Record<Platform, string> = {
  taobao: "淘宝",
  tmall: "天猫",
  jd: "京东",
  pdd: "拼多多",
  douyin: "抖音",
  xiaohongshu: "小红书",
  shopify: "Shopify",
  other: "其他",
}

const PLATFORMS = Object.keys(PLATFORM_LABELS) as Platform[]

function CompetitorsPage() {
  const queryClient = useQueryClient()
  const [editing, setEditing] = useState<CompetitorPublic | null>(null)
  const [createOpen, setCreateOpen] = useState(false)
  const [expandedId, setExpandedId] = useState<string | null>(null)
  const [importFor, setImportFor] = useState<CompetitorPublic | null>(null)

  const competitorsQuery = useQuery({
    queryKey: ["competitors"],
    queryFn: async () =>
      (await CompetitorsService.listCompetitors()).data,
  })

  const createMutation = useMutation({
    mutationFn: async (body: CompetitorCreate) =>
      (
        await CompetitorsService.createCompetitorEndpoint({ body })
      ).data,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["competitors"] })
      setCreateOpen(false)
    },
  })

  const updateMutation = useMutation({
    mutationFn: async ({
      id,
      body,
    }: {
      id: string
      body: CompetitorUpdate
    }) =>
      (
        await CompetitorsService.updateCompetitorEndpoint({
          path: { competitor_id: id },
          body,
        })
      ).data,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["competitors"] })
      setEditing(null)
    },
  })

  const archiveMutation = useMutation({
    mutationFn: async (id: string) =>
      (
        await CompetitorsService.archiveCompetitorEndpoint({
          path: { competitor_id: id },
        })
      ).data,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["competitors"] })
      setExpandedId(null)
    },
  })

  const competitors = competitorsQuery.data?.data ?? []
  const active = competitors.filter((c) => c.status !== "archived")
  const archived = competitors.filter((c) => c.status === "archived")

  return (
    <div className="p-6 space-y-6">
      <div className="flex items-center justify-between">
        <h1 className="text-2xl font-semibold">竞品监控</h1>
        <Button size="sm" onClick={() => setCreateOpen(true)}>
          <Plus className="size-4" /> 新建竞品
        </Button>
      </div>

      {competitorsQuery.isLoading ? (
        <Skeleton className="h-40 w-full" />
      ) : competitorsQuery.isError ? (
        <p className="text-sm text-destructive">加载竞品列表失败</p>
      ) : active.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          暂无竞品，点击右上角「新建竞品」开始
        </p>
      ) : (
        <div className="space-y-3">
          {active.map((c) => (
            <CompetitorCard
              key={c.id}
              competitor={c}
              expanded={expandedId === c.id}
              onToggle={() =>
                setExpandedId(expandedId === c.id ? null : c.id)
              }
              onEdit={() => setEditing(c)}
              onArchive={() => archiveMutation.mutate(c.id)}
              onImport={() => setImportFor(c)}
            />
          ))}
        </div>
      )}

      {archived.length > 0 && (
        <Card>
          <CardHeader className="pb-2 pt-3">
            <CardTitle className="text-sm text-muted-foreground">
              已归档（{archived.length}）
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-1">
            {archived.map((c) => (
              <div
                key={c.id}
                className="flex items-center justify-between text-sm"
              >
                <span className="text-muted-foreground">
                  {c.name}（{PLATFORM_LABELS[c.platform]}）
                </span>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() =>
                    updateMutation.mutate({
                      id: c.id,
                      body: { status: "active" },
                    })
                  }
                >
                  恢复
                </Button>
              </div>
            ))}
          </CardContent>
        </Card>
      )}

      <CreateCompetitorDialog
        open={createOpen}
        onOpenChange={setCreateOpen}
        onSubmit={(body) => createMutation.mutate(body)}
        submitting={createMutation.isPending}
        error={createMutation.isError ? createMutation.error : null}
      />

      <EditCompetitorDialog
        competitor={editing}
        onClose={() => setEditing(null)}
        onSubmit={(body) =>
          editing && updateMutation.mutate({ id: editing.id, body })
        }
        submitting={updateMutation.isPending}
      />

      {importFor && (
        <CsvImportDialog
          competitorId={importFor.id}
          competitorName={importFor.name}
          open={true}
          onOpenChange={(open) => !open && setImportFor(null)}
        />
      )}
    </div>
  )
}

interface CompetitorCardProps {
  competitor: CompetitorPublic
  expanded: boolean
  onToggle: () => void
  onEdit: () => void
  onArchive: () => void
  onImport: () => void
}

function CompetitorCard({
  competitor,
  expanded,
  onToggle,
  onEdit,
  onArchive,
  onImport,
}: CompetitorCardProps) {
  return (
    <Card>
      <CardHeader className="pt-3 pb-2">
        <div className="flex items-center justify-between gap-2">
          <button
            type="button"
            className="flex items-center gap-2 text-left flex-1"
            onClick={onToggle}
          >
            {expanded ? (
              <ChevronDown className="size-4 text-muted-foreground shrink-0" />
            ) : (
              <ChevronRight className="size-4 text-muted-foreground shrink-0" />
            )}
            <span className="font-medium">{competitor.name}</span>
            <Badge variant="secondary">
              {PLATFORM_LABELS[competitor.platform]}
            </Badge>
            {competitor.status === "inactive" && (
              <Badge variant="outline">停用</Badge>
            )}
          </button>
          <div className="flex items-center gap-1">
            <Button size="sm" variant="ghost" onClick={onImport}>
              导入 CSV
            </Button>
            <Button
              size="icon"
              variant="ghost"
              className="size-7"
              onClick={onEdit}
            >
              <Pencil className="size-3.5" />
            </Button>
            <Button
              size="icon"
              variant="ghost"
              className="size-7 text-destructive"
              onClick={onArchive}
            >
              <Trash2 className="size-3.5" />
            </Button>
          </div>
        </div>
        {competitor.note && (
          <p className="text-xs text-muted-foreground pl-6">
            {competitor.note}
          </p>
        )}
      </CardHeader>
      {expanded && (
        <CardContent className="pt-0 space-y-4">
          <Separator />
          <CompetitorProductsBlock competitorId={competitor.id} />
        </CardContent>
      )}
    </Card>
  )
}

function CompetitorProductsBlock({ competitorId }: { competitorId: string }) {
  const queryClient = useQueryClient()
  const [addOpen, setAddOpen] = useState(false)
  const [expandedProductId, setExpandedProductId] = useState<string | null>(
    null,
  )

  const productsQuery = useQuery({
    queryKey: ["competitor-products", competitorId],
    queryFn: async () =>
      (
        await CompetitorProductsService.productsListCompetitorProducts({
          query: { competitor_id: competitorId, status: "active" },
        })
      ).data,
  })

  const createProductMutation = useMutation({
    mutationFn: async (body: CompetitorProductCreate) =>
      (
        await CompetitorProductsService.productsCreateCompetitorProductEndpoint(
          { body },
        )
      ).data,
    onSuccess: () => {
      queryClient.invalidateQueries({
        queryKey: ["competitor-products", competitorId],
      })
      setAddOpen(false)
    },
  })

  const archiveProductMutation = useMutation({
    mutationFn: async (id: string) =>
      (
        await CompetitorProductsService.productsArchiveCompetitorProductEndpoint(
          { path: { competitor_product_id: id } },
        )
      ).data,
    onSuccess: () => {
      queryClient.invalidateQueries({
        queryKey: ["competitor-products", competitorId],
      })
      setExpandedProductId(null)
    },
  })

  const products = productsQuery.data?.data ?? []

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <h4 className="text-sm font-medium">竞品 SKU</h4>
        <Button size="sm" variant="outline" onClick={() => setAddOpen(true)}>
          <Plus className="size-4" /> 添加
        </Button>
      </div>

      {productsQuery.isLoading ? (
        <Skeleton className="h-20 w-full" />
      ) : products.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          暂无竞品 SKU
        </p>
      ) : (
        <div className="rounded-md border divide-y">
          {products.map((p) => (
            <CompetitorProductRow
              key={p.id}
              product={p}
              expanded={expandedProductId === p.id}
              onToggle={() =>
                setExpandedProductId(
                  expandedProductId === p.id ? null : p.id,
                )
              }
              onArchive={() => archiveProductMutation.mutate(p.id)}
            />
          ))}
        </div>
      )}

      <AddProductDialog
        competitorId={competitorId}
        open={addOpen}
        onOpenChange={setAddOpen}
        onSubmit={(body) => createProductMutation.mutate(body)}
        submitting={createProductMutation.isPending}
      />
    </div>
  )
}

interface CompetitorProductRowProps {
  product: CompetitorProductPublic
  expanded: boolean
  onToggle: () => void
  onArchive: () => void
}

function CompetitorProductRow({
  product,
  expanded,
  onToggle,
  onArchive,
}: CompetitorProductRowProps) {
  return (
    <div>
      <div className="flex items-center justify-between gap-2 px-3 py-2">
        <button
          type="button"
          className="flex items-center gap-2 text-left flex-1 text-sm"
          onClick={onToggle}
        >
          {expanded ? (
            <ChevronDown className="size-3.5 text-muted-foreground shrink-0" />
          ) : (
            <ChevronRight className="size-3.5 text-muted-foreground shrink-0" />
          )}
          <span>{product.display_name}</span>
          <span className="text-xs text-muted-foreground">
            {product.external_id}
          </span>
          {product.product_url && (
            <a
              href={product.product_url}
              target="_blank"
              rel="noopener noreferrer"
              className="text-xs text-primary underline"
              onClick={(e) => e.stopPropagation()}
            >
              链接
            </a>
          )}
        </button>
        <Button
          size="icon"
          variant="ghost"
          className="size-6 text-destructive"
          onClick={onArchive}
        >
          <Trash2 className="size-3" />
        </Button>
      </div>
      {expanded && (
        <div className="px-3 pb-3">
          <PriceHistoryChart competitorProductId={product.id} />
        </div>
      )}
    </div>
  )
}

function extractErrorMessage(error: unknown): string {
  if (error && typeof error === "object" && "detail" in error) {
    const detail = (error as { detail: unknown }).detail
    if (typeof detail === "string") return detail
    if (Array.isArray(detail)) {
      const first = detail[0] as { msg?: string } | undefined
      if (first?.msg) return first.msg
    }
  }
  return "请求失败，请重试"
}

interface CreateCompetitorDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  onSubmit: (body: CompetitorCreate) => void
  submitting: boolean
  error: unknown
}

function CreateCompetitorDialog({
  open,
  onOpenChange,
  onSubmit,
  submitting,
  error,
}: CreateCompetitorDialogProps) {
  const [name, setName] = useState("")
  const [platform, setPlatform] = useState<Platform>("taobao")
  const [note, setNote] = useState("")

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>新建竞品</DialogTitle>
        </DialogHeader>
        <div className="space-y-3">
          <div className="space-y-1">
            <Label htmlFor="competitor-name">名称</Label>
            <Input
              id="competitor-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="如：竞品 A 旗舰店"
            />
          </div>
          <div className="space-y-1">
            <Label>平台</Label>
            <Select
              value={platform}
              onValueChange={(v) => setPlatform(v as Platform)}
            >
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {PLATFORMS.map((p) => (
                  <SelectItem key={p} value={p}>
                    {PLATFORM_LABELS[p]}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="space-y-1">
            <Label htmlFor="competitor-note">备注</Label>
            <Input
              id="competitor-note"
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder="可选"
            />
          </div>
          {!!error && (
            <p className="text-sm text-destructive">
              {extractErrorMessage(error)}
            </p>
          )}
        </div>
        <DialogFooter>
          <Button
            variant="outline"
            onClick={() => onOpenChange(false)}
          >
            取消
          </Button>
          <Button
            disabled={!name.trim() || submitting}
            onClick={() =>
              onSubmit({
                name: name.trim(),
                platform,
                note: note.trim() || null,
              })
            }
          >
            {submitting ? "创建中…" : "创建"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

interface EditCompetitorDialogProps {
  competitor: CompetitorPublic | null
  onClose: () => void
  onSubmit: (body: CompetitorUpdate) => void
  submitting: boolean
}

function EditCompetitorDialog({
  competitor,
  onClose,
  onSubmit,
  submitting,
}: EditCompetitorDialogProps) {
  const [name, setName] = useState("")
  const [note, setNote] = useState("")
  const [lastId, setLastId] = useState<string | null>(null)

  if (competitor && competitor.id !== lastId) {
    setLastId(competitor.id)
    setName(competitor.name)
    setNote(competitor.note ?? "")
  }

  return (
    <Dialog open={competitor !== null} onOpenChange={(o) => !o && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>编辑竞品</DialogTitle>
        </DialogHeader>
        <div className="space-y-3">
          <div className="space-y-1">
            <Label htmlFor="edit-competitor-name">名称</Label>
            <Input
              id="edit-competitor-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
          </div>
          <div className="space-y-1">
            <Label htmlFor="edit-competitor-note">备注</Label>
            <Input
              id="edit-competitor-note"
              value={note}
              onChange={(e) => setNote(e.target.value)}
            />
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            取消
          </Button>
          <Button
            disabled={!name.trim() || submitting}
            onClick={() =>
              onSubmit({ name: name.trim(), note: note.trim() || null })
            }
          >
            {submitting ? "保存中…" : "保存"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

interface AddProductDialogProps {
  competitorId: string
  open: boolean
  onOpenChange: (open: boolean) => void
  onSubmit: (body: CompetitorProductCreate) => void
  submitting: boolean
}

function AddProductDialog({
  competitorId,
  open,
  onOpenChange,
  onSubmit,
  submitting,
}: AddProductDialogProps) {
  const [externalId, setExternalId] = useState("")
  const [displayName, setDisplayName] = useState("")
  const [productUrl, setProductUrl] = useState("")

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>添加竞品 SKU</DialogTitle>
        </DialogHeader>
        <div className="space-y-3">
          <div className="space-y-1">
            <Label htmlFor="product-external-id">平台商品 ID</Label>
            <Input
              id="product-external-id"
              value={externalId}
              onChange={(e) => setExternalId(e.target.value)}
              placeholder="竞品在平台上的商品 ID"
            />
          </div>
          <div className="space-y-1">
            <Label htmlFor="product-display-name">显示名称</Label>
            <Input
              id="product-display-name"
              value={displayName}
              onChange={(e) => setDisplayName(e.target.value)}
            />
          </div>
          <div className="space-y-1">
            <Label htmlFor="product-url">商品链接</Label>
            <Input
              id="product-url"
              value={productUrl}
              onChange={(e) => setProductUrl(e.target.value)}
              placeholder="可选，https://…"
            />
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            取消
          </Button>
          <Button
            disabled={!externalId.trim() || !displayName.trim() || submitting}
            onClick={() =>
              onSubmit({
                competitor_id: competitorId,
                external_id: externalId.trim(),
                display_name: displayName.trim(),
                product_url: productUrl.trim() || null,
              })
            }
          >
            {submitting ? "添加中…" : "添加"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
