import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { AgentEntryCard } from "@/components/Dashboard/AgentEntryCard"

describe("AgentEntryCard", () => {
  it("links to the analysis agent page", () => {
    render(<AgentEntryCard />)
    const link = screen.getByRole("link", { name: /经营分析/ })
    expect(link).toHaveAttribute("href", "/analysis")
  })
})
