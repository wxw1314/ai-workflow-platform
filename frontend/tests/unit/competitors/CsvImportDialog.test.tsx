import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react"
import type { ReactNode } from "react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { CompetitorImportsService } from "@/client"
import { CsvImportDialog } from "@/components/Competitors/CsvImportDialog"

function renderInQuery(ui: ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <QueryClientProvider client={client}>{ui}</QueryClientProvider>,
  )
}

const defaultProps = {
  competitorId: "comp-1",
  competitorName: "测试竞品",
  open: true,
  onOpenChange: vi.fn(),
}

function makeFile(name = "import.csv", sizeMb = 0.001) {
  const f = new File(["external_id,display_name\n"], name, {
    type: "text/csv",
  })
  Object.defineProperty(f, "size", { value: Math.round(sizeMb * 1024 * 1024) })
  return f
}

describe("CsvImportDialog", () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    vi.spyOn(
      CompetitorImportsService,
      "importsReadImportBatches",
    ).mockResolvedValue({ data: { data: [] } } as never)
  })

  it("renders dialog title and download template button", async () => {
    renderInQuery(<CsvImportDialog {...defaultProps} />)
    await screen.findByText(/CSV 导入 · 测试竞品/)
    expect(screen.getByRole("button", { name: "下载模板" })).toBeInTheDocument()
  })

  it("shows empty import history state", async () => {
    renderInQuery(<CsvImportDialog {...defaultProps} />)
    await screen.findByText("暂无导入历史")
  })

  it("shows import history rows when batches exist", async () => {
    vi.spyOn(
      CompetitorImportsService,
      "importsReadImportBatches",
    ).mockResolvedValue({
      data: {
        data: [
          {
            id: "b1",
            filename: "test.csv",
            inserted: 5,
            skipped: 1,
            rejected: 0,
            created_at: "2026-12-01T10:00:00Z",
          },
        ],
      },
    } as never)
    renderInQuery(<CsvImportDialog {...defaultProps} />)
    await screen.findByText("test.csv")
    expect(screen.getByText("5/1/0")).toBeInTheDocument()
  })

  it("shows file size error when file exceeds 2MB", async () => {
    renderInQuery(<CsvImportDialog {...defaultProps} />)
    await screen.findByText("暂无导入历史")

    const bigFile = makeFile("big.csv", 3)
    const input = document.querySelector('input[type="file"]') as HTMLInputElement
    await act(async () => {
      fireEvent.change(input, { target: { files: [bigFile] } })
    })
    expect(screen.getByText("文件超过 2MB 上限")).toBeInTheDocument()
  })

  it("preview button is disabled with no file selected", async () => {
    renderInQuery(<CsvImportDialog {...defaultProps} />)
    await screen.findByText("暂无导入历史")
    expect(screen.getByRole("button", { name: "预检" })).toBeDisabled()
  })

  it("calls preview API and shows row summary on success", async () => {
    const previewSpy = vi
      .spyOn(CompetitorImportsService, "importsPreviewImport")
      .mockResolvedValue({
        data: {
          dry_run: true,
          status: "ok",
          total_rows: 3,
          valid_rows: 2,
          rejected_rows: 1,
          rows: [
            {
              row_number: 2,
              outcome: "will_reject",
              errors: ["external_id 重复"],
            },
          ],
        },
      } as never)

    renderInQuery(<CsvImportDialog {...defaultProps} />)
    await screen.findByText("暂无导入历史")

    const input = document.querySelector('input[type="file"]') as HTMLInputElement
    await act(async () => {
      fireEvent.change(input, { target: { files: [makeFile()] } })
    })
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "预检" }))
    })

    await screen.findByText(/总行数: 3/)
    expect(previewSpy).toHaveBeenCalledOnce()
    expect(screen.getByText("external_id 重复")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /确认导入/ })).toBeInTheDocument()
  })

  it("calls import API and shows completion message on confirm", async () => {
    vi.spyOn(CompetitorImportsService, "importsPreviewImport").mockResolvedValue(
      {
        data: {
          dry_run: true,
          status: "ok",
          total_rows: 2,
          valid_rows: 2,
          rejected_rows: 0,
          rows: [],
        },
      } as never,
    )
    const importSpy = vi
      .spyOn(CompetitorImportsService, "importsImportCsv")
      .mockResolvedValue({
        data: {
          dry_run: false,
          batch_id: "batch-abc",
          status: "ok",
          total_rows: 2,
          inserted: 2,
          skipped: 0,
          rejected_rows: 0,
          rows: [],
        },
      } as never)

    renderInQuery(<CsvImportDialog {...defaultProps} />)
    await screen.findByText("暂无导入历史")

    const input = document.querySelector('input[type="file"]') as HTMLInputElement
    await act(async () => {
      fireEvent.change(input, { target: { files: [makeFile()] } })
    })
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "预检" }))
    })
    await screen.findByRole("button", { name: /确认导入/ })
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /确认导入/ }))
    })

    await waitFor(() =>
      expect(screen.getByText(/批次 ID: batch-abc/)).toBeInTheDocument(),
    )
    expect(importSpy).toHaveBeenCalledOnce()
  })
})
