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

const mockHide = jest.fn<Promise<void>, []>();

interface ProgressOptions {
  sandbox?: boolean;
  stillIndexing?: boolean;
}

function progress(
  useCase: UseCase,
  steps: Partial<ChecklistSteps> = {},
  { sandbox = true, stillIndexing = false }: ProgressOptions = {}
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
    sandbox_available: sandbox,
    still_indexing: stillIndexing,
  });
  return { useCase, ...computed, hide: mockHide };
}

function href(name: string): string | null {
  return screen
    .getByRole("link", { name: new RegExp(name) })
    .getAttribute("href");
}

beforeEach(() => {
  localStorage.clear();
  mockHide.mockReset().mockResolvedValue(undefined);
});

const ALL_DONE: Partial<ChecklistSteps> = {
  question: true,
  file: true,
  agent: true,
  scheduled_task: true,
  invite: true,
};

describe("getting started card", () => {
  test("ticks the done steps and points at the next one", () => {
    render(<GettingStartedCard progress={progress("hr")} />);

    expect(screen.getByText("Get started")).toBeVisible();
    expect(screen.getByText("1/6")).toBeVisible();
    expect(screen.getByText("Connect a source")).toBeVisible();
    // A ticked step says so to a screen reader too.
    expect(screen.getAllByText("Done")).toHaveLength(1);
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
    expect(href("Schedule a weekly automation")).toBe(
      "/app/automations/new?template=teamUpdate"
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
    expect(href("Schedule a weekly automation")).toBe(
      "/app/automations/new?template=customerFeedback"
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
    render(
      <GettingStartedCard progress={progress("hr", {}, { sandbox: false })} />
    );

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

  test("offers the agent while the first source still indexes", () => {
    render(
      <GettingStartedCard
        progress={progress("hr", {}, { stillIndexing: true })}
      />
    );

    expect(
      screen.getByText("Still indexing. Build your HR helper while you wait.")
    ).toBeVisible();
    expect(href("Build HR helper")).toBe("/app/agents");
  });

  test("says nothing about indexing once a question is asked", () => {
    render(
      <GettingStartedCard
        progress={progress("hr", { question: true }, { stillIndexing: true })}
      />
    );

    expect(screen.queryByText(/Still indexing/)).not.toBeInTheDocument();
  });

  test("all done offers to hide the card", async () => {
    const user = setupUser();
    render(<GettingStartedCard progress={progress("hr", ALL_DONE)} />);

    expect(screen.getByText("You are all set")).toBeVisible();
    expect(screen.queryByRole("link")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Hide" }));
    expect(mockHide).toHaveBeenCalled();
  });
});
