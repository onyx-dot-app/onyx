/**
 * @jest-environment jsdom
 */
import { render, screen, waitFor } from "@tests/setup/test-utils";
import { mockFetch, settleRequests } from "@tests/setup/integrationTestUtils";
import {
  ONBOARDING_CREATOR,
  finishedOnboardingRecord as record,
} from "@tests/setup/playgroundOnboardingTestUtils";
import { clearDraft, writeDraft } from "@/hooks/useDraft";
import { NEW_AGENT_DRAFT_KEY } from "@/lib/agents/newAgentDraft";
import { useGuidedAgentEditor } from "@/lib/playground-onboarding/hooks";
import type { PlaygroundOnboarding } from "@/lib/playground-onboarding/types";

const ONBOARDING_URL = "/api/playground/onboarding";

let mockParams = new URLSearchParams();
let mockPlayground = true;
let mockUserId = ONBOARDING_CREATOR;

jest.mock("@opal/navigation", () => ({
  ...jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation"),
  useSearchParams: () => mockParams,
}));
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({ user: { id: mockUserId }, isAdmin: true }),
}));
jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => ({ is_playground: mockPlayground }),
}));

function Probe({ isNewAgent = true }: { isNewAgent?: boolean }) {
  const guided = useGuidedAgentEditor(isNewAgent);
  return (
    <p data-testid="guided">
      {guided === undefined
        ? "pending"
        : guided
          ? `${guided.template.name}|${guided.useCase}|${guided.backFromDocumentSet}`
          : "none"}
    </p>
  );
}

function serve(stored: PlaygroundOnboarding) {
  return mockFetch({ [`GET ${ONBOARDING_URL}`]: stored });
}

beforeEach(() => {
  mockParams = new URLSearchParams({ guided: "hrHelper" });
  mockPlayground = true;
  mockUserId = ONBOARDING_CREATOR;
  // The picker leaves a draft before it opens the editor.
  writeDraft(NEW_AGENT_DRAFT_KEY, { name: "HR helper" });
});

afterEach(() => {
  jest.restoreAllMocks();
  clearDraft(NEW_AGENT_DRAFT_KEY);
});

describe("useGuidedAgentEditor", () => {
  test("names the template the creator picked", async () => {
    serve(record());
    render(<Probe />);

    await waitFor(() =>
      expect(screen.getByTestId("guided")).toHaveTextContent(
        "HR helper|hr|false"
      )
    );
  });

  test("knows the creator is back from making a document set", async () => {
    mockParams = new URLSearchParams({ guided: "hrHelper", back: "set" });
    serve(record());
    render(<Probe />);

    await waitFor(() =>
      expect(screen.getByTestId("guided")).toHaveTextContent(
        "HR helper|hr|true"
      )
    );
  });

  test("gives a workspace with no use case the general set", async () => {
    mockParams = new URLSearchParams({ guided: "knowledgeAssistant" });
    serve(record({ use_case: null }));
    render(<Probe />);

    await waitFor(() =>
      expect(screen.getByTestId("guided")).toHaveTextContent(
        "Knowledge assistant|other|false"
      )
    );
  });

  test.each([
    ["another admin", () => (mockUserId = "someone-else"), true],
    [
      "a template of another use case",
      () => (mockParams = new URLSearchParams({ guided: "dealAssistant" })),
      true,
    ],
    ["an existing agent", () => undefined, false],
    [
      "an editor opened with no draft, as Back after a create",
      () => clearDraft(NEW_AGENT_DRAFT_KEY),
      true,
    ],
  ])("is null for %s", async (_why, arrange, isNewAgent) => {
    arrange();
    const fetchMock = serve(record());
    render(<Probe isNewAgent={isNewAgent} />);

    await settleRequests(fetchMock);
    expect(screen.getByTestId("guided")).toHaveTextContent("none");
  });

  test("is pending while the onboarding record loads", async () => {
    let answer: (body: unknown) => void = () => {};
    mockFetch({
      [`GET ${ONBOARDING_URL}`]: () =>
        new Promise((resolve) => {
          answer = resolve;
        }),
    });
    render(<Probe />);

    await waitFor(() =>
      expect(screen.getByTestId("guided")).toHaveTextContent("pending")
    );
    answer(record());
    await waitFor(() =>
      expect(screen.getByTestId("guided")).toHaveTextContent(
        "HR helper|hr|false"
      )
    );
  });

  test("asks nothing off the playground", () => {
    mockPlayground = false;
    const fetchMock = serve(record());
    render(<Probe />);

    expect(screen.getByTestId("guided")).toHaveTextContent("none");
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
