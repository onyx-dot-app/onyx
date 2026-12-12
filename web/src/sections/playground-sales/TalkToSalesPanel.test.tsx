import { render, screen, waitFor } from "@tests/setup/test-utils";
import userEvent from "@testing-library/user-event";
import { mockFetch, requestBody } from "@tests/setup/integrationTestUtils";
import TalkToSalesPanel from "@/sections/playground-sales/TalkToSalesPanel";

const LEAD_URL = "/api/playground/trial/talk-to-sales";

jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => ({
    is_playground: true,
    playground_sales_email_enabled: true,
  }),
}));
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({ isAdmin: true, user: { email: "sam@acme.com" } }),
}));

afterEach(() => jest.restoreAllMocks());

function renderOpen(onClose = jest.fn()) {
  render(<TalkToSalesPanel source="corner" onClose={onClose} />);
  return onClose;
}

describe("Talk to sales panel", () => {
  test("sends the question by email and confirms", async () => {
    const user = userEvent.setup();
    const fetchMock = mockFetch({ [`POST ${LEAD_URL}`]: null });
    const onClose = renderOpen();

    await user.click(screen.getByRole("button", { name: "Ask by email" }));
    expect(screen.getByDisplayValue("sam@acme.com")).toBeInTheDocument();
    await user.type(
      screen.getByRole("textbox", { name: /What Would You Like/ }),
      "  Pricing?  "
    );
    await user.click(screen.getByRole("button", { name: "Send" }));

    expect(
      await screen.findByText("Thanks. We will reply by email.")
    ).toBeInTheDocument();
    expect(requestBody(fetchMock, "POST", LEAD_URL)).toEqual({
      kind: "email",
      message: "Pricing?",
      source: "corner",
    });
    await user.click(screen.getByRole("button", { name: "Back to Onyx" }));
    expect(onClose).toHaveBeenCalled();
  });

  test("an empty question still sends, without a message", async () => {
    const user = userEvent.setup();
    const fetchMock = mockFetch({ [`POST ${LEAD_URL}`]: null });
    renderOpen();

    await user.click(screen.getByRole("button", { name: "Ask by email" }));
    await user.click(screen.getByRole("button", { name: "Send" }));

    await screen.findByText("Thanks. We will reply by email.");
    expect(requestBody(fetchMock, "POST", LEAD_URL)).toEqual({
      kind: "email",
      source: "corner",
    });
  });

  test("a failed send keeps the question", async () => {
    const user = userEvent.setup();
    mockFetch({
      [`POST ${LEAD_URL}`]: new Response(JSON.stringify({ detail: "down" }), {
        status: 500,
      }),
    });
    renderOpen();

    await user.click(screen.getByRole("button", { name: "Ask by email" }));
    await user.type(
      screen.getByRole("textbox", { name: /What Would You Like/ }),
      "Pricing?"
    );
    await user.click(screen.getByRole("button", { name: "Send" }));

    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Send" })).toBeEnabled()
    );
    expect(screen.getByDisplayValue("Pricing?")).toBeInTheDocument();
    expect(
      screen.queryByText("Thanks. We will reply by email.")
    ).not.toBeInTheDocument();
  });

  test("Back returns to the choices", async () => {
    const user = userEvent.setup();
    renderOpen();

    await user.click(screen.getByRole("button", { name: "Ask by email" }));
    await user.click(screen.getByRole("button", { name: "Back" }));

    expect(
      screen.getByRole("button", { name: "Ask by email" })
    ).toBeInTheDocument();
  });
});
