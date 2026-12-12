import { render, screen } from "@tests/setup/test-utils";
import userEvent from "@testing-library/user-event";
import { toast } from "@opal/layouts";
import { FetchError } from "@/lib/fetcher";
import {
  SalesPanelContext,
  usePlaygroundRefusalToast,
  useSalesHandoff,
} from "@/lib/playground-sales/hooks";

jest.mock("@opal/layouts", () => ({
  toast: { error: jest.fn() },
}));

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
        {handoff.kind}|
        {handoff.kind === "none" ? "" : handoff.withTail("Done.")}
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
    expect(renderWithPanel()).toHaveTextContent("panel|Done. Talk to sales.");

    await userEvent.click(
      screen.getByRole("button", { name: "Talk to sales" })
    );

    expect(mockOpen).toHaveBeenCalledWith("corner");
  });

  test("a member asks their admin", () => {
    mockIsAdmin = false;
    expect(renderWithPanel()).toHaveTextContent(
      "askAdmin|Done. Contact your admin."
    );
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

describe("playground refusal toast", () => {
  const refusal = new FetchError("x", 429, {
    detail: "Your team has used the playground's 1 GB of file storage.",
    policy: "playground",
  });

  function RefusalProbe({ error }: { error: unknown }) {
    const showRefusal = usePlaygroundRefusalToast();
    return (
      <button onClick={() => showRefusal(error) || toast.error("own message")}>
        fail
      </button>
    );
  }

  async function failWith(error: unknown) {
    render(
      <SalesPanelContext.Provider value={mockOpen}>
        <RefusalProbe error={error} />
      </SalesPanelContext.Provider>
    );
    await userEvent.click(screen.getByRole("button", { name: "fail" }));
  }

  beforeEach(() => {
    jest.mocked(toast.error).mockClear();
    mockOpen.mockClear();
  });

  test("an admin gets the sentence and an action that opens the panel", async () => {
    await failWith(refusal);

    const [text, options] = jest.mocked(toast.error).mock.calls[0]!;
    expect(text).toBe(refusal.info?.detail);
    options?.action?.onClick();
    expect(mockOpen).toHaveBeenCalledWith("refusal-toast");
  });

  test("a member reads the way to their admin", async () => {
    mockIsAdmin = false;
    await failWith(refusal);

    expect(toast.error).toHaveBeenCalledWith(
      `${refusal.info?.detail} Contact your admin.`,
      undefined
    );
  });

  test("any other error is left to the caller", async () => {
    await failWith(new FetchError("x", 500, { detail: "Boom." }));

    expect(toast.error).toHaveBeenCalledTimes(1);
    expect(toast.error).toHaveBeenCalledWith("own message");
  });
});
