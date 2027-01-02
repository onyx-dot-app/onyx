import { act, render, screen } from "@tests/setup/test-utils";
import { ErrorBanner } from "@/lib/timeline/chat/message/ErrorBanner";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import { RATE_LIMITED_ERROR_CODE } from "@/app/app/types";
import type { SalesHandoff } from "@/lib/playground-sales/types";
import {
  ASK_ADMIN_HANDOFF,
  NO_HANDOFF,
  panelHandoff,
} from "@tests/setup/salesHandoffTestUtils";

const mockOpenPanel = jest.fn();
let mockHandoff: SalesHandoff = NO_HANDOFF;

jest.mock("@/lib/playground-sales/hooks", () => ({
  useSalesHandoff: () => mockHandoff,
}));

test("a lost connection shows as reconnecting only while the chat follows the response", () => {
  const store = useChatSessionStore.getState();
  store.createSession("session", { chatState: "streaming" });
  store.setCurrentSession("session");
  render(<ErrorBanner error="network error" streamLost />);
  expect(screen.getByRole("status")).toHaveTextContent("Reconnecting…");
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();

  act(() => store.updateChatState("session", "unconfirmed"));
  expect(screen.getByRole("alert")).toHaveTextContent("network error");
  expect(screen.queryByRole("status")).not.toBeInTheDocument();
});

describe("rate-limit error banner", () => {
  beforeEach(() => {
    jest.useFakeTimers();
    jest.setSystemTime(new Date("2026-07-28T12:00:00Z"));
    mockHandoff = NO_HANDOFF;
  });

  afterEach(() => {
    jest.useRealTimers();
  });

  test("announces the failure, without the countdown", () => {
    render(
      <ErrorBanner
        error="You've reached the usage budget for your account."
        errorCode={RATE_LIMITED_ERROR_CODE}
        details={{ reset_at: "2026-07-28T12:00:30Z" }}
      />
    );

    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent(
      "You've reached the usage budget for your account."
    );
    expect(alert).not.toHaveTextContent(/Resets in/);
  });

  test("updates when the reset time is reached", () => {
    render(
      <ErrorBanner
        error="You've reached the usage budget for your account."
        errorCode={RATE_LIMITED_ERROR_CODE}
        details={{ reset_at: "2026-07-28T12:00:30Z" }}
      />
    );

    expect(screen.getByText(/Resets in 1 minute/)).toBeInTheDocument();

    act(() => {
      jest.advanceTimersByTime(30_000);
    });

    expect(screen.getByText("You can try again now.")).toBeInTheDocument();
  });

  function renderPlaygroundLimit() {
    render(
      <ErrorBanner
        error="Your team has used this trial week's allowance."
        errorCode={RATE_LIMITED_ERROR_CODE}
        details={{ policy: "playground", reset_at: "2026-07-31T12:00:00Z" }}
      />
    );
  }

  test("a playground limit gives an admin the panel and shows no countdown", () => {
    mockHandoff = panelHandoff(mockOpenPanel);
    renderPlaygroundLimit();

    expect(
      screen.getByText("This is a playground limit. Your own Onyx has none.")
    ).toBeInTheDocument();
    screen.getByRole("button", { name: "Talk to sales" }).click();
    expect(mockOpenPanel).toHaveBeenCalled();
    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.queryByText(/Resets in/)).toBeNull();
  });

  test("a playground limit sends a member to their admin", () => {
    mockHandoff = ASK_ADMIN_HANDOFF;
    renderPlaygroundLimit();

    expect(
      screen.getByText(
        "This is a playground limit. Your own Onyx has none. Contact your admin."
      )
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Talk to sales" })).toBeNull();
  });

  test("a cloud limit has no sales link", () => {
    render(
      <ErrorBanner
        error="You've reached the usage budget for your account."
        errorCode={RATE_LIMITED_ERROR_CODE}
        details={{ scope: "user", policy: "cloud_trial" }}
      />
    );

    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.queryByText(/playground limit/)).toBeNull();
  });
});

describe("error banner copy button", () => {
  const copyButton = () =>
    screen.queryByTestId("chat-error-banner/copy-button");

  test("an error without a stack trace has no copy button of its own", () => {
    render(<ErrorBanner error="The model did not answer." />);
    expect(copyButton()).toBeNull();
  });

  test("an error with a stack trace has a copy button", () => {
    render(<ErrorBanner error="The model did not answer." stackTrace="at a" />);
    expect(copyButton()).toBeInTheDocument();
  });

  test("under response text, only an error with a stack trace keeps its copy button", () => {
    const { unmount } = render(
      <ErrorBanner error="The model did not answer." hideFooter />
    );
    expect(copyButton()).toBeNull();
    unmount();
    render(
      <ErrorBanner
        error="The model did not answer."
        stackTrace="at a"
        hideFooter
      />
    );
    expect(copyButton()).toBeInTheDocument();
  });
});
