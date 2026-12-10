import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { DemoDataBadge } from "@/components/Dashboard/DemoDataBadge"

describe("DemoDataBadge", () => {
  it("renders a demo-data label when isDemo is true", () => {
    render(<DemoDataBadge isDemo />)
    expect(screen.getByText("演示数据")).toBeInTheDocument()
  })

  it("renders nothing when isDemo is false", () => {
    const { container } = render(<DemoDataBadge isDemo={false} />)
    expect(container).toBeEmptyDOMElement()
  })
})
