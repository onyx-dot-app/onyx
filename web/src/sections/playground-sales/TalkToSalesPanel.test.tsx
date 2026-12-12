import { render, screen, waitFor } from "@tests/setup/test-utils";
import userEvent from "@testing-library/user-event";
import { mockFetch, requestBody } from "@tests/setup/integrationTestUtils";
import TalkToSalesPanel from "@/sections/playground-sales/TalkToSalesPanel";

const LEAD_URL = "/api/playground/trial/talk-to-sales";

let mockSettings = {
  is_playground: true,
  playground_sales_email_enabled: true,
  playground_sales_cal_link: "team/onyx/demo" as string | null,
};
jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => mockSettings,
}));
// The real view loads cal.com; this one books at a click.
jest.mock("@/sections/playground-sales/BookCallView", () => ({
  __esModule: true,
  default: ({ onBooked }: { onBooked: () => void }) => (
    <button onClick={onBooked}>Fake booking</button>
  ),
}));
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({ isAdmin: true, user: { email: "sam@acme.com" } }),
}));

beforeEach(() => {
  mockSettings = {
    is_playground: true,
    playground_sales_email_enabled: true,
    playground_sales_cal_link: "team/onyx/demo",
  };
});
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

  test("Back keeps the draft, and a pending send cannot be sent twice", async () => {
    const user = userEvent.setup();
    let answer: (value: Response) => void = () => undefined;
    const fetchMock = jest
      .spyOn(global, "fetch")
      .mockReturnValue(new Promise<Response>((resolve) => (answer = resolve)));
    renderOpen();

    await user.click(screen.getByRole("button", { name: "Ask by email" }));
    const question = screen.getByRole("textbox", {
      name: /What Would You Like/,
    });
    await user.type(question, "Pricing?");
    await user.click(screen.getByRole("button", { name: "Back" }));
    await user.click(screen.getByRole("button", { name: "Ask by email" }));
    expect(
      screen.getByRole("textbox", { name: /What Would You Like/ })
    ).toHaveValue("Pricing?");

    await user.click(screen.getByRole("button", { name: "Send" }));
    await user.click(screen.getByRole("button", { name: "Back" }));
    await user.click(screen.getByRole("button", { name: "Ask by email" }));
    expect(screen.getByRole("button", { name: /Sending/ })).toBeDisabled();
    expect(fetchMock).toHaveBeenCalledTimes(1);

    answer(new Response(null, { status: 204 }));
    expect(
      await screen.findByText("Thanks. We will reply by email.")
    ).toBeInTheDocument();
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

  test("a booked call confirms and tells sales", async () => {
    const user = userEvent.setup();
    const fetchMock = mockFetch({ [`POST ${LEAD_URL}`]: null });
    renderOpen();

    await user.click(
      screen.getByRole("button", { name: "Book a 30-minute call" })
    );
    await user.click(screen.getByRole("button", { name: "Fake booking" }));

    expect(await screen.findByText("Your call is booked")).toBeInTheDocument();
    await waitFor(() =>
      expect(requestBody(fetchMock, "POST", LEAD_URL)).toEqual({
        kind: "call",
        source: "corner",
      })
    );
  });

  test("without a sales address a booked call confirms without a lead", async () => {
    mockSettings = { ...mockSettings, playground_sales_email_enabled: false };
    const user = userEvent.setup();
    const fetchMock = mockFetch({});
    renderOpen();

    expect(
      screen.queryByRole("button", { name: "Ask by email" })
    ).not.toBeInTheDocument();
    await user.click(
      screen.getByRole("button", { name: "Book a 30-minute call" })
    );
    await user.click(screen.getByRole("button", { name: "Fake booking" }));

    expect(await screen.findByText("Your call is booked")).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  test("without a booking link only the email is offered", () => {
    mockSettings = { ...mockSettings, playground_sales_cal_link: null };
    renderOpen();

    expect(
      screen.queryByRole("button", { name: "Book a 30-minute call" })
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Ask by email" })
    ).toBeInTheDocument();
  });
});
