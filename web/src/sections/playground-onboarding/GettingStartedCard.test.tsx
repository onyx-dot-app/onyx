/**
 * @jest-environment jsdom
 */
import { render, screen, setupUser } from "@tests/setup/test-utils";
import {
  checklistProgress,
  type ChecklistProgress,
} from "@/lib/playground-onboarding/checklist";
import type { GettingStarted } from "@/lib/playground-onboarding/hooks";
import type {
  ChecklistSteps,
  UseCase,
} from "@/lib/playground-onboarding/types";
import GettingStartedCard, {
  COLLAPSED_STORAGE_KEY,
} from "@/sections/playground-onboarding/GettingStartedCard";

jest.mock("@opal/navigation", () => ({
  ...jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation"),
  useNavigation: () => ({
    linkTo: (href: string) => ({ href, onClick: jest.fn() }),
  }),
}));
jest.mock("@/lib/sidebar/hooks", () => ({
  useNewSessionLink: () => (userPrompt?: string) => ({
    href: userPrompt
      ? `/app?${new URLSearchParams({ "user-prompt": userPrompt })}`
      : "/app",
    onClick: jest.fn(),
  }),
  useWindowHomes: () => ({
    chat: { href: "/app", onClick: jest.fn() },
    agents: { href: "/app/agents", onClick: jest.fn() },
  }),
}));
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({ user: { email: "sam@acme.com" } }),
}));

function progress(
  useCase: UseCase,
  steps: Partial<ChecklistSteps> = {},
  sandbox_available = true
): GettingStarted {
  const computed: ChecklistProgress = checklistProgress({
    steps: {
      source: true,
      question: false,
      file: false,
      agent: false,
      scheduled_task: false,
      invite: false,
      ...steps,
    },
    sandbox_available,
  });
  return { useCase, ...computed };
}

function href(name: string): string | null {
  return screen
    .getByRole("link", { name: new RegExp(name) })
    .getAttribute("href");
}

beforeEach(() => {
  localStorage.clear();
});

describe("getting started card", () => {
  test("ticks the done steps and points at the next one", () => {
    render(<GettingStartedCard progress={progress("hr")} />);

    expect(screen.getByText("Get started")).toBeVisible();
    expect(screen.getByText("1/6")).toBeVisible();
    expect(screen.getByText("Connect a source")).toBeVisible();
    expect(
      screen.queryByRole("link", { name: /Connect a source/ })
    ).not.toBeInTheDocument();
    expect(
      screen.getByText("Try: What is our parental leave policy?")
    ).toBeVisible();
    expect(screen.getAllByRole("link")).toHaveLength(5);
  });

  test("each open step opens the place where it is done", () => {
    render(<GettingStartedCard progress={progress("hr", { source: false })} />);

    expect(href("Connect a source")).toBe("/admin/connectors");
    expect(href("Ask a question")).toBe("/app");
    expect(href("Build an agent")).toBe("/app/agents");
    expect(href("Schedule a weekly task")).toBe(
      "/app/scheduled-tasks/new?template=teamUpdate"
    );
    expect(href("Invite a teammate")).toBe("/admin/users");
    const file = new URL(href("Make a file") ?? "", "http://localhost");
    expect(file.pathname).toBe("/app");
    expect(file.searchParams.get("user-prompt")).toBe(
      "Make a one-page PDF of our leave policy from the handbook."
    );
  });

  test("the hints and links follow the use case", () => {
    render(
      <GettingStartedCard
        progress={progress("support", {
          question: true,
          file: true,
          agent: true,
        })}
      />
    );

    expect(
      screen.getByText("A Friday digest of customer feedback")
    ).toBeVisible();
    expect(href("Schedule a weekly task")).toBe(
      "/app/scheduled-tasks/new?template=customerFeedback"
    );
  });

  test("the invite hint names the creator's email domain", () => {
    render(
      <GettingStartedCard
        progress={progress("other", {
          question: true,
          file: true,
          agent: true,
          scheduled_task: true,
        })}
      />
    );

    expect(
      screen.getByText("Colleagues with an @acme.com email")
    ).toBeVisible();
  });

  test("leaves out the file step without a sandbox", () => {
    render(<GettingStartedCard progress={progress("hr", {}, false)} />);

    expect(screen.getByText("1/5")).toBeVisible();
    expect(screen.queryByText(/Make a file/)).not.toBeInTheDocument();
  });

  test("collapsing keeps the header and is kept in this browser", async () => {
    const user = setupUser();
    const { unmount } = render(
      <GettingStartedCard progress={progress("hr")} />
    );

    await user.click(
      screen.getByRole("button", { name: "Collapse the checklist" })
    );

    expect(screen.getByText("1/6")).toBeVisible();
    expect(screen.queryByText("Ask a question")).not.toBeInTheDocument();
    expect(localStorage.getItem(COLLAPSED_STORAGE_KEY)).toBe("true");

    unmount();
    render(<GettingStartedCard progress={progress("hr")} />);
    expect(
      screen.getByRole("button", { name: "Expand the checklist" })
    ).toBeVisible();
  });
});
