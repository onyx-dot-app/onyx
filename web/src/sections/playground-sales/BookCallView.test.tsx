import { render, screen, waitFor } from "@tests/setup/test-utils";
import type { CalApi } from "@/lib/calcom/embed";
import BookCallView from "@/sections/playground-sales/BookCallView";

const calls: unknown[][] = [];
const mockApi: CalApi = (...args) => {
  calls.push(args);
};

let mockLoad: () => Promise<CalApi> = () => Promise.resolve(mockApi);
jest.mock("@/lib/calcom/embed", () => ({
  getCalApi: () => mockLoad(),
}));

beforeEach(() => {
  calls.length = 0;
  mockLoad = () => Promise.resolve(mockApi);
});

function callOf(name: string): Record<string, unknown> {
  const found = calls.find((args) => args[0] === name);
  if (!found) throw new Error(`no ${name} call`);
  return found[1] as Record<string, unknown>;
}

function renderView(onBooked = jest.fn()) {
  return render(
    <BookCallView
      calLink="team/onyx/demo"
      email="sam@acme.com"
      source="corner"
      onBack={jest.fn()}
      onBooked={onBooked}
    />
  );
}

describe("book a call", () => {
  test("embeds the booking page with the admin's email and the source", async () => {
    renderView();

    await waitFor(() => expect(() => callOf("inline")).not.toThrow());
    const inline = callOf("inline");
    expect(inline.calLink).toBe("team/onyx/demo");
    expect(inline.config).toMatchObject({
      layout: "month_view",
      email: "sam@acme.com",
      "metadata[source]": "corner",
    });
  });

  test("reports a booking, and stops listening when it closes", async () => {
    const onBooked = jest.fn();
    const { unmount } = renderView(onBooked);

    await waitFor(() => expect(() => callOf("on")).not.toThrow());
    const listener = callOf("on");
    expect(listener.action).toBe("bookingSuccessful");
    (listener.callback as () => void)();
    expect(onBooked).toHaveBeenCalledTimes(1);

    unmount();
    expect(callOf("off")).toEqual(listener);
  });

  test("links to the booking page when cal.com's script does not load", async () => {
    mockLoad = () => Promise.reject(new Error("did not load"));
    renderView();

    expect(
      await screen.findByText("The booking page did not load.")
    ).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: /Open the booking page/ })
    ).toHaveAttribute("href", "https://cal.com/team/onyx/demo");
  });
});
