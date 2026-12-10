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
import type { PlaygroundOnboarding } from "@/lib/playground-onboarding/types";
import PlaygroundOnboardingGate from "@/sections/playground-onboarding/PlaygroundOnboardingGate";

const ONBOARDING_URL = "/api/playground/onboarding";
const CAPS_URL = "/api/manage/admin/playground-caps";
const CONNECTORS_URL = "/api/manage/connector-status";
const FEDERATED_URL = "/api/federated";
const CREATOR = "user-1";

// The caps notice renders Opal markdown. Under Jest, react-markdown's default
// export loads as a module object, so render the source text as is.
jest.mock("react-markdown", () => ({
  __esModule: true,
  default: ({ children }: { children?: string }) => children ?? null,
}));
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({ user: { id: CREATOR }, isAdmin: true }),
}));
jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => ({ is_playground: true, logoUrl: null }),
}));

function record(
  fields: Partial<PlaygroundOnboarding> = {}
): PlaygroundOnboarding {
  return {
    owner_user_id: CREATOR,
    role: null,
    team_size: null,
    use_case: null,
    industry: null,
    company_confirmed: null,
    company: null,
    lookup_done: true,
    step: "role",
    source_skipped: false,
    completed_at: null,
    ...fields,
  };
}

afterEach(() => {
  jest.restoreAllMocks();
});

describe("playground onboarding gate", () => {
  test("asks the creator, and a tap saves the answer and the next step", async () => {
    const fetchMock = mockFetch({
      [`GET ${ONBOARDING_URL}`]: record(),
      [`PATCH ${ONBOARDING_URL}`]: record({ role: "other", step: "team_size" }),
    });
    const user = setupUser();
    render(<PlaygroundOnboardingGate />);

    await user.click(await screen.findByText("Something else"));

    expect(
      await screen.findByRole("heading", { name: "How big is your team?" })
    ).toBeInTheDocument();
    expect(requestBody(fetchMock, "PATCH", ONBOARDING_URL)).toEqual({
      role: "other",
      step: "team_size",
    });
  });

  test.each([
    ["another admin", record({ owner_user_id: "someone-else" })],
    ["the finished creator", record({ step: "done" })],
  ])("shows nothing to %s", async (_who, stored) => {
    const fetchMock = mockFetch({ [`GET ${ONBOARDING_URL}`]: stored });
    render(<PlaygroundOnboardingGate />);

    // Let the record arrive and render before checking that nothing shows.
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    await act(async () => {
      await fetchMock.mock.results[0]?.value;
    });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  test("confirming the company found saves its industry", async () => {
    const fetchMock = mockFetch({
      [`GET ${ONBOARDING_URL}`]: record({
        step: "industry",
        company: {
          company_name: "Acme",
          industry: "computer software",
          employee_count: 120,
          size: "51-200",
        },
      }),
      [`PATCH ${ONBOARDING_URL}`]: record({ step: "source" }),
    });
    const user = setupUser();
    render(<PlaygroundOnboardingGate />);

    expect(await screen.findByText("Acme")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Yes, that's right" }));

    await waitFor(() =>
      expect(requestBody(fetchMock, "PATCH", ONBOARDING_URL)).toEqual({
        company_confirmed: true,
        industry: "computer software",
        step: "source",
      })
    );
  });

  test("asks for the industry when no company was found", async () => {
    const fetchMock = mockFetch({
      [`GET ${ONBOARDING_URL}`]: record({ step: "industry" }),
      [`PATCH ${ONBOARDING_URL}`]: record({ step: "source" }),
    });
    const user = setupUser();
    render(<PlaygroundOnboardingGate />);

    await user.click(await screen.findByText("Healthcare"));

    await waitFor(() =>
      expect(requestBody(fetchMock, "PATCH", ONBOARDING_URL)).toEqual({
        industry: "healthcare",
        step: "source",
      })
    );
  });

  test("runs the company lookup when it has not run yet", async () => {
    const fetchMock = mockFetch({
      [`GET ${ONBOARDING_URL}`]: record({ lookup_done: false }),
      [`POST ${ONBOARDING_URL}/company-lookup`]: record({ lookup_done: true }),
    });
    render(<PlaygroundOnboardingGate />);

    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        `${ONBOARDING_URL}/company-lookup`,
        expect.objectContaining({ method: "POST" })
      )
    );
  });

  test("an answer saved while the lookup runs still moves on", async () => {
    let finishLookup: (body: unknown) => void = () => {};
    let finishSave: (body: unknown) => void = () => {};
    mockFetch({
      [`GET ${ONBOARDING_URL}`]: record({ lookup_done: false }),
      [`POST ${ONBOARDING_URL}/company-lookup`]: () =>
        new Promise((resolve) => {
          finishLookup = resolve;
        }),
      [`PATCH ${ONBOARDING_URL}`]: () =>
        new Promise((resolve) => {
          finishSave = resolve;
        }),
    });
    const user = setupUser();
    render(<PlaygroundOnboardingGate />);

    // The lookup answers while the save is still on its way.
    await user.click(await screen.findByText("Something else"));
    await act(async () => {
      finishLookup(record({ lookup_done: true }));
    });
    await act(async () => {
      finishSave(record({ role: "other", step: "team_size" }));
    });

    expect(
      await screen.findByRole("heading", { name: "How big is your team?" })
    ).toBeInTheDocument();
  });

  test("a confirmed company without an industry asks for one", async () => {
    const fetchMock = mockFetch({
      [`GET ${ONBOARDING_URL}`]: record({
        step: "industry",
        company: {
          company_name: "Acme",
          industry: null,
          employee_count: null,
          size: "11-50",
        },
      }),
      [`PATCH ${ONBOARDING_URL}`]: record({ step: "source" }),
    });
    const user = setupUser();
    render(<PlaygroundOnboardingGate />);

    await user.click(
      await screen.findByRole("button", { name: "Yes, that's right" })
    );
    await user.click(await screen.findByText("Retail"));

    await waitFor(() =>
      expect(requestBody(fetchMock, "PATCH", ONBOARDING_URL)).toEqual({
        industry: "retail",
        company_confirmed: true,
        step: "source",
      })
    );
  });

  test("the creator can leave the source for later", async () => {
    const fetchMock = mockFetch({
      [`GET ${ONBOARDING_URL}`]: record({ step: "source", use_case: "hr" }),
      [`GET ${CAPS_URL}`]: { connectors: { used: 0, limit: 5 } },
      [`GET ${CONNECTORS_URL}`]: [],
      [`PATCH ${ONBOARDING_URL}`]: record({ step: "done" }),
    });
    const user = setupUser();
    render(<PlaygroundOnboardingGate />);

    expect(await screen.findByText("Google Drive")).toBeInTheDocument();
    await user.click(
      screen.getByRole("button", { name: "I'll do this later" })
    );

    await waitFor(() =>
      expect(requestBody(fetchMock, "PATCH", ONBOARDING_URL)).toEqual({
        source_skipped: true,
        step: "done",
      })
    );
  });

  test("a connector added from the admin pages moves on to indexing", async () => {
    const fetchMock = mockFetch({
      [`GET ${ONBOARDING_URL}`]: record({ step: "source" }),
      // No connector cap here, as on a tenant whose cap sales lifted.
      [`GET ${CAPS_URL}`]: {},
      [`GET ${CONNECTORS_URL}`]: [{ cc_pair_id: 1, source: "file" }],
      [`PATCH ${ONBOARDING_URL}`]: record({ step: "indexing" }),
    });
    render(<PlaygroundOnboardingGate />);

    await waitFor(() =>
      expect(requestBody(fetchMock, "PATCH", ONBOARDING_URL)).toEqual({
        step: "indexing",
      })
    );
  });

  test("Continue retries a failed move to indexing", async () => {
    let patches = 0;
    mockFetch({
      [`GET ${ONBOARDING_URL}`]: record({ step: "source" }),
      [`GET ${CAPS_URL}`]: {},
      [`GET ${CONNECTORS_URL}`]: [{ cc_pair_id: 1, source: "file" }],
      [`GET ${FEDERATED_URL}`]: [],
      [`PATCH ${ONBOARDING_URL}`]: () => {
        patches += 1;
        return patches === 1
          ? new Response(JSON.stringify({ detail: "down" }), { status: 500 })
          : record({ step: "indexing" });
      },
    });
    const user = setupUser();
    render(<PlaygroundOnboardingGate />);

    const retry = await screen.findByRole("button", { name: "Continue" });
    await waitFor(() => expect(patches).toBe(1));
    await waitFor(() => expect(retry).toBeEnabled());
    await user.click(retry);

    await waitFor(() => expect(patches).toBe(2));
  });
});
