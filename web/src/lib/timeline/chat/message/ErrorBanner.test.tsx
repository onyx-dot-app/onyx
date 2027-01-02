import { act, render, screen, setupUser } from "@tests/setup/test-utils";
import {
  ErrorBanner,
  ErrorCard,
} from "@/lib/timeline/chat/message/ErrorBanner";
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

  test("the card alone, as under response text, keeps the copy button of a stack trace", () => {
    const { unmount } = render(<ErrorCard error="The model did not answer." />);
    expect(copyButton()).toBeNull();
    unmount();
    render(<ErrorCard error="The model did not answer." stackTrace="at a" />);
    expect(copyButton()).toBeInTheDocument();
  });
});

describe("error banner toolbar", () => {
  const regenerate = () => screen.queryByTestId("chat-error-banner/regenerate");

  test("a retryable error has Regenerate in its toolbar and no Retry button", async () => {
    const user = setupUser();
    const resubmit = jest.fn();
    render(
      <ErrorBanner error="The model did not answer." resubmit={resubmit} />
    );
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    await user.click(screen.getByTestId("chat-error-banner/regenerate"));
    expect(resubmit).toHaveBeenCalledTimes(1);
  });

  test.each([
    ["an error that cannot be sent again", {}],
    [
      "an error marked not retryable",
      { resubmit: jest.fn(), isRetryable: false },
    ],
    [
      "a usage limit",
      { resubmit: jest.fn(), errorCode: RATE_LIMITED_ERROR_CODE },
    ],
  ])("%s has no Regenerate", (_name, props) => {
    render(<ErrorBanner error="The model did not answer." {...props} />);
    expect(regenerate()).toBeNull();
  });
});
