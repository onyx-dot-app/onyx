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
const CREATOR = "user-1";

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
});
