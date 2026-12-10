/**
 * @jest-environment jsdom
 */
import { act, render, screen, waitFor } from "@tests/setup/test-utils";
import { mockFetch, requestBody } from "@tests/setup/integrationTestUtils";
import { useGettingStarted } from "@/lib/playground-onboarding/hooks";
import type {
  ChecklistStatus,
  PlaygroundOnboarding,
} from "@/lib/playground-onboarding/types";

const ONBOARDING_URL = "/api/playground/onboarding";
const CHECKLIST_URL = "/api/playground/onboarding/checklist";
const CREATOR = "user-1";

let mockPlayground = true;
let mockUserId = CREATOR;

jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({ user: { id: mockUserId }, isAdmin: true }),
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
    use_case: "engineering",
    industry: "software",
    company_confirmed: false,
    company: null,
    lookup_done: true,
    step: "done",
    source_skipped: false,
    completed_at: null,
    checklist_hidden: false,
    ...fields,
  };
}

const STATUS: ChecklistStatus = {
  steps: {
    source: true,
    question: false,
    file: false,
    agent: false,
    scheduled_task: false,
    invite: false,
  },
  sandbox_available: false,
  still_indexing: false,
};

function Probe() {
  const progress = useGettingStarted();
  return (
    <>
      <p data-testid="progress">
        {progress
          ? `${progress.useCase} ${progress.done}/${progress.total} ${progress.current}`
          : "none"}
      </p>
      {progress && <button onClick={() => void progress.hide()}>Hide</button>}
    </>
  );
}

const ALL_DONE: ChecklistStatus = {
  ...STATUS,
  steps: {
    source: true,
    question: true,
    file: true,
    agent: true,
    scheduled_task: true,
    invite: true,
  },
};

function serve(
  stored: PlaygroundOnboarding,
  status: ChecklistStatus | (() => ChecklistStatus) = STATUS
) {
  return mockFetch({
    [`GET ${ONBOARDING_URL}`]: stored,
    [`GET ${CHECKLIST_URL}`]: status,
    [`PATCH ${ONBOARDING_URL}`]: { ...stored, checklist_hidden: true },
  });
}

function askedForChecklist(fetchMock: ReturnType<typeof mockFetch>): boolean {
  return fetchMock.mock.calls.some(([url]) => String(url) === CHECKLIST_URL);
}

/** Lets every mocked request settle, so a null answer is the final one. */
async function settle(fetchMock: ReturnType<typeof mockFetch>): Promise<void> {
  await waitFor(() => expect(fetchMock).toHaveBeenCalled());
  await act(async () => {
    await Promise.all(fetchMock.mock.results.map((result) => result.value));
  });
}

beforeEach(() => {
  mockPlayground = true;
  mockUserId = CREATOR;
});

afterEach(() => {
  jest.restoreAllMocks();
});

describe("useGettingStarted", () => {
  test("gives the creator their steps once onboarding is done", async () => {
    serve(record());
    render(<Probe />);

    await waitFor(() =>
      expect(screen.getByTestId("progress")).toHaveTextContent(
        "engineering 1/5 question"
      )
    );
  });

  test("treats a workspace with no use case as other", async () => {
    serve(record({ use_case: null }));
    render(<Probe />);

    await waitFor(() =>
      expect(screen.getByTestId("progress")).toHaveTextContent("other")
    );
  });

  test.each([
    ["another admin", () => (mockUserId = "someone-else"), record()],
    ["onboarding is not done", () => undefined, record({ step: "indexing" })],
    ["a hidden checklist", () => undefined, record({ checklist_hidden: true })],
  ])("asks nothing for %s", async (_why, arrange, stored) => {
    arrange();
    const fetchMock = serve(stored);
    render(<Probe />);

    await settle(fetchMock);
    expect(screen.getByTestId("progress")).toHaveTextContent("none");
    expect(askedForChecklist(fetchMock)).toBe(false);
  });

  test("asks nothing off the playground", () => {
    mockPlayground = false;
    const fetchMock = serve(record());
    render(<Probe />);

    expect(screen.getByTestId("progress")).toHaveTextContent("none");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  test("hiding saves it for good and drops the checklist", async () => {
    const fetchMock = serve(record(), ALL_DONE);
    render(<Probe />);

    (await screen.findByRole("button", { name: "Hide" })).click();

    await waitFor(() =>
      expect(screen.getByTestId("progress")).toHaveTextContent("none")
    );
    expect(requestBody(fetchMock, "PATCH", ONBOARDING_URL)).toEqual({
      checklist_hidden: true,
    });
  });

  test("hiding keeps the card when a step un-ticked since the last poll", async () => {
    const answers = [ALL_DONE, STATUS];
    const fetchMock = serve(record(), () => answers.shift() ?? STATUS);
    render(<Probe />);

    (await screen.findByRole("button", { name: "Hide" })).click();

    await waitFor(() =>
      expect(screen.getByTestId("progress")).toHaveTextContent(
        "engineering 1/5 question"
      )
    );
    expect(
      fetchMock.mock.calls.some(([, init]) => init?.method === "PATCH")
    ).toBe(false);
  });
});
