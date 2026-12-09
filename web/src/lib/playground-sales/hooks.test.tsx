import { render, screen } from "@tests/setup/test-utils";
import userEvent from "@testing-library/user-event";
import {
  SalesPanelContext,
  useSalesHandoff,
} from "@/lib/playground-sales/hooks";

let mockSettings: {
  is_playground?: boolean;
  playground_sales_email_enabled?: boolean;
} = {};
let mockIsAdmin = true;

jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => mockSettings,
}));
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({ isAdmin: mockIsAdmin, user: { email: "sam@acme.com" } }),
}));

function Probe() {
  const handoff = useSalesHandoff("corner");
  return (
    <>
      <p data-testid="handoff">
        {handoff.kind}|{handoff.kind === "none" ? "" : handoff.tail}
      </p>
      {handoff.kind === "panel" && (
        <button onClick={handoff.action.onClick}>{handoff.action.label}</button>
      )}
    </>
  );
}

const mockOpen = jest.fn();

function renderWithPanel() {
  render(
    <SalesPanelContext.Provider value={mockOpen}>
      <Probe />
    </SalesPanelContext.Provider>
  );
  return screen.getByTestId("handoff");
}

beforeEach(() => {
  mockSettings = { is_playground: true, playground_sales_email_enabled: true };
  mockIsAdmin = true;
});

describe("sales handoff", () => {
  test("an admin on the playground opens the panel from the source", async () => {
    expect(renderWithPanel()).toHaveTextContent("panel|Talk to sales.");

    await userEvent.click(
      screen.getByRole("button", { name: "Talk to sales" })
    );

    expect(mockOpen).toHaveBeenCalledWith("corner");
  });

  test("a member asks their admin", () => {
    mockIsAdmin = false;
    expect(renderWithPanel()).toHaveTextContent("askAdmin|Contact your admin.");
  });

  test("off the playground there is no handoff", () => {
    mockSettings = {
      is_playground: false,
      playground_sales_email_enabled: true,
    };
    expect(renderWithPanel()).toHaveTextContent("none|");
  });

  test("an admin gets no handoff while no choice is set up", () => {
    mockSettings = {
      is_playground: true,
      playground_sales_email_enabled: false,
    };
    expect(renderWithPanel()).toHaveTextContent("none|");
  });

  test("an admin gets no handoff outside the panel's provider", () => {
    render(<Probe />);
    expect(screen.getByTestId("handoff")).toHaveTextContent("none|");
  });
});
