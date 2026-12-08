/**
 * @jest-environment jsdom
 */
import {
  act,
  render,
  screen,
  setupUser,
  waitFor,
} from "@tests/setup/test-utils";
import { mockFetch, requestBody } from "@tests/setup/integrationTestUtils";
import { NEW_AGENT_DRAFT_KEY } from "@/lib/agents/newAgentDraft";
import type { MinimalAgent } from "@/lib/agents/types";
import type { PlaygroundOnboarding } from "@/lib/playground-onboarding/types";
import { Permission } from "@/lib/types";
import GuidedAgentPicker from "@/sections/playground-onboarding/GuidedAgentPicker";

const ONBOARDING_URL = "/api/playground/onboarding";
const AGENTS_URL = "/api/persona";
const CREATOR = "user-1";
const TITLE = "Pick an agent to start with";

const mockGo = jest.fn();
let mockPlayground = true;
let mockPermissions: string[] = [Permission.FULL_ADMIN_PANEL_ACCESS];

jest.mock("@opal/navigation", () => ({
  ...jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation"),
  useNavigation: () => ({ go: mockGo }),
}));
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({
    user: { id: CREATOR },
    isAdmin: true,
    permissions: mockPermissions,
  }),
}));
jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => ({ is_playground: mockPlayground }),
}));

function record(
  fields: Partial<PlaygroundOnboarding> = {}
): PlaygroundOnboarding {
  return {
    owner_user_id: CREATOR,
    role: "other",
    team_size: "two_to_ten",
    use_case: "hr",
    industry: "software",
    company_confirmed: false,
    company: null,
    lookup_done: true,
    step: "done",
    source_skipped: false,
    completed_at: null,
    agent_picker_dismissed: false,
    ...fields,
  };
}

const BUILT_IN: Partial<MinimalAgent> = { id: 0, builtin_persona: true };
const CUSTOM: Partial<MinimalAgent> = { id: 5, builtin_persona: false };

function serve(stored: PlaygroundOnboarding, agents = [BUILT_IN]) {
  return mockFetch({
    [`GET ${ONBOARDING_URL}`]: stored,
    [`GET ${AGENTS_URL}`]: agents,
    [`PATCH ${ONBOARDING_URL}`]: { ...stored, agent_picker_dismissed: true },
  });
}

/** Lets every mocked request settle, so a hidden picker has had its chance. */
async function settle(fetchMock: ReturnType<typeof mockFetch>): Promise<void> {
  await waitFor(() => expect(fetchMock).toHaveBeenCalled());
  await act(async () => {
    await Promise.all(fetchMock.mock.results.map((result) => result.value));
  });
}

function expectClosed(): void {
  expect(screen.queryByText(TITLE)).not.toBeInTheDocument();
}

beforeEach(() => {
  mockGo.mockReset();
  mockPlayground = true;
  mockPermissions = [Permission.FULL_ADMIN_PANEL_ACCESS];
  sessionStorage.clear();
});

afterEach(() => {
  jest.restoreAllMocks();
});

describe("guided agent picker", () => {
  test("offers the creator three agents for their use case", async () => {
    serve(record());
    render(<GuidedAgentPicker />);

    expect(await screen.findByText(TITLE)).toBeInTheDocument();
    expect(screen.getByRole("dialog")).toHaveAccessibleDescription(
      /^Made for policies and HR, from your answers\./
    );
    for (const name of ["HR helper", "New-hire guide", "Policy checker"]) {
      expect(screen.getByRole("button", { name })).toBeInTheDocument();
    }
  });

  test("gives a workspace with no use case the general set", async () => {
    serve(record({ use_case: null }));
    render(<GuidedAgentPicker />);

    expect(
      await screen.findByRole("button", { name: "Knowledge assistant" })
    ).toBeInTheDocument();
    expect(screen.getByRole("dialog")).toHaveAccessibleDescription(
      "Made for your documents. Each one opens filled in; you add your documents and create it."
    );
  });

  test.each([
    ["the workspace has an agent", record(), [BUILT_IN, CUSTOM]],
    [
      "the creator asked not to see it",
      record({ agent_picker_dismissed: true }),
      [BUILT_IN],
    ],
    ["another admin", record({ owner_user_id: "someone-else" }), [BUILT_IN]],
    ["onboarding is not done", record({ step: "indexing" }), [BUILT_IN]],
  ])("stays closed when %s", async (_why, stored, agents) => {
    const fetchMock = serve(stored, agents);
    render(<GuidedAgentPicker />);

    await settle(fetchMock);
    expectClosed();
  });

  test("stays closed for someone who cannot create agents", async () => {
    mockPermissions = [Permission.READ_AGENTS];
    const fetchMock = serve(record());
    render(<GuidedAgentPicker />);

    await settle(fetchMock);
    expectClosed();
  });

  test("asks nothing off the playground", async () => {
    mockPlayground = false;
    const fetchMock = serve(record());
    render(<GuidedAgentPicker />);

    await settle(fetchMock);
    expectClosed();
    expect(
      fetchMock.mock.calls.some(([url]) => String(url) === ONBOARDING_URL)
    ).toBe(false);
  });

  test("picking an agent fills the editor's draft and opens it", async () => {
    serve(record());
    const user = setupUser();
    render(<GuidedAgentPicker />);

    await user.click(await screen.findByRole("button", { name: "HR helper" }));

    expect(mockGo).toHaveBeenCalledWith("/app/agents/create?guided=hrHelper");
    const draft = JSON.parse(
      sessionStorage.getItem(NEW_AGENT_DRAFT_KEY) ?? "{}"
    );
    expect(draft).toMatchObject({
      name: "HR helper",
      icon_name: "BooksLine",
      enable_knowledge: true,
      is_public: true,
    });
    expect(draft.starter_messages).toHaveLength(3);
  });

  test("a draft storage refuses leaves no old draft behind", async () => {
    sessionStorage.setItem(
      NEW_AGENT_DRAFT_KEY,
      JSON.stringify({ name: "Old" })
    );
    jest.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("full", "QuotaExceededError");
    });
    serve(record());
    const user = setupUser();
    render(<GuidedAgentPicker />);

    await user.click(await screen.findByRole("button", { name: "HR helper" }));

    expect(sessionStorage.getItem(NEW_AGENT_DRAFT_KEY)).toBeNull();
  });

  test("start from scratch drops an old draft and opens the empty editor", async () => {
    sessionStorage.setItem(
      NEW_AGENT_DRAFT_KEY,
      JSON.stringify({ name: "Old" })
    );
    serve(record());
    const user = setupUser();
    render(<GuidedAgentPicker />);

    await user.click(
      await screen.findByRole("button", { name: "Start from scratch" })
    );

    expect(mockGo).toHaveBeenCalledWith("/app/agents/create");
    expect(sessionStorage.getItem(NEW_AGENT_DRAFT_KEY)).toBeNull();
  });

  test("closing hides it for this visit and saves nothing", async () => {
    const fetchMock = serve(record());
    const user = setupUser();
    render(<GuidedAgentPicker />);

    await user.click(await screen.findByRole("button", { name: "Close" }));

    expectClosed();
    expect(
      fetchMock.mock.calls.some(([, init]) => init?.method === "PATCH")
    ).toBe(false);
  });

  test("closing gives focus back to what had it", async () => {
    serve(record());
    const user = setupUser();
    render(
      <>
        <input aria-label="Search agents" />
        <GuidedAgentPicker />
      </>
    );
    const search = screen.getByRole("textbox", { name: "Search agents" });
    search.focus();

    await screen.findByText(TITLE);
    await user.keyboard("{Escape}");

    expectClosed();
    await waitFor(() => expect(search).toHaveFocus());
  });

  test("closing with the box ticked saves the choice", async () => {
    const fetchMock = serve(record());
    const user = setupUser();
    render(<GuidedAgentPicker />);

    await user.click(
      await screen.findByRole("checkbox", { name: "Don't show this again" })
    );
    await user.click(screen.getByRole("button", { name: "Close" }));

    await waitFor(() =>
      expect(requestBody(fetchMock, "PATCH", ONBOARDING_URL)).toEqual({
        agent_picker_dismissed: true,
      })
    );
    expectClosed();
  });

  test.each([["HR helper"], ["Start from scratch"]])(
    "a ticked box is saved when the creator leaves with %s",
    async (button) => {
      const fetchMock = serve(record());
      const user = setupUser();
      render(<GuidedAgentPicker />);

      await user.click(await screen.findByText("Don't show this again"));
      await user.click(screen.getByRole("button", { name: button }));

      await waitFor(() =>
        expect(requestBody(fetchMock, "PATCH", ONBOARDING_URL)).toEqual({
          agent_picker_dismissed: true,
        })
      );
      expect(mockGo).toHaveBeenCalled();
    }
  );
});
