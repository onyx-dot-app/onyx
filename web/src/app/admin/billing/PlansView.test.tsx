import { render, screen } from "@tests/setup/test-utils";
import PlansView from "@/app/admin/billing/PlansView";

describe("PlansView", () => {
  it("offers only Enterprise, through sales", () => {
    render(<PlansView />);

    expect(screen.getByLabelText("Enterprise plan card")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Contact Sales" })).toHaveAttribute(
      "href",
      "https://www.onyx.app/contact-sales"
    );
    expect(
      screen.getByText("Inherit Document Permissions")
    ).toBeInTheDocument();
    expect(screen.queryByText(/Business/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("shows the current plan label instead of Contact Sales", () => {
    render(<PlansView isCurrentPlan />);

    expect(screen.getByText("Your Current Plan")).toBeInTheDocument();
    expect(
      screen.queryByRole("link", { name: "Contact Sales" })
    ).not.toBeInTheDocument();
  });
});
