import { render, screen } from "@tests/setup/test-utils";
import userEvent from "@testing-library/user-event";
import ChromeHeaderEnd from "@/layouts/chromes/ChromeHeaderEnd";
import { SalesPanelContext } from "@/lib/playground-sales/hooks";

let mockSettings: {
  is_playground?: boolean;
  playground_trial_end?: string | null;
  playground_sales_email_enabled?: boolean;
} = {};
let mockIsAdmin = true;

jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => mockSettings,
}));
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({ isAdmin: mockIsAdmin }),
}));

const inDays = (days: number) =>
  new Date(Date.now() + (days * 24 + 1) * 60 * 60 * 1000).toISOString();

function renderEnd(open = jest.fn()) {
  const view = render(
    <SalesPanelContext.Provider value={open}>
      <ChromeHeaderEnd />
    </SalesPanelContext.Provider>
  );
  return { ...view, open };
}

beforeEach(() => {
  mockIsAdmin = true;
  mockSettings = {
    is_playground: true,
    playground_trial_end: inDays(12),
    playground_sales_email_enabled: true,
  };
});

describe("chrome header end", () => {
  test("shows an admin the days left and Talk to sales, which opens the panel", async () => {
    const { open } = renderEnd();

    expect(screen.getByText(/days left/)).toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: "Talk to sales" })
    );
    expect(open).toHaveBeenCalledWith("corner");
  });

  test("shows a member the days left only", () => {
    mockIsAdmin = false;
    renderEnd();

    expect(screen.getByText(/days left/)).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Talk to sales" })
    ).not.toBeInTheDocument();
  });

  test("is empty off the playground", () => {
    mockSettings = { ...mockSettings, is_playground: false };
    const { container } = renderEnd();
    expect(container).toBeEmptyDOMElement();
  });

  test("is empty while the end date is unknown", () => {
    mockSettings = { is_playground: true, playground_trial_end: null };
    const { container } = render(<ChromeHeaderEnd />);
    expect(container).toBeEmptyDOMElement();
  });
});
