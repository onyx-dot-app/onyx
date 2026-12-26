import {
  act,
  render,
  screen,
  setupUser,
  waitFor,
} from "@tests/setup/test-utils";
import {
  makeAccess,
  makeMemberIntegration,
} from "@tests/setup/memberIntegrationTestUtils";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import { followChatStream } from "@/lib/chat/settleChatSession";
import { useToolRequestUi } from "@/lib/chat/toolApprovals";
import type { MemberIntegration } from "@/lib/integrations/types";
import type {
  ConnectTarget,
  ToolQuestionRequest,
} from "@/app/app/services/streamingModels";
import {
  keepUnsavedChrome,
  unsavedChrome,
} from "@/lib/chat/browser/chromeChoice";
import { SWR_KEYS } from "@/lib/swr-keys";
import ToolConnectCard, {
  ToolBrowserSwitchCard,
} from "@/lib/timeline/chat/message/messageComponents/ToolConnectCard";

jest.mock("@/lib/chat/settleChatSession", () => ({
  ...jest.requireActual("@/lib/chat/settleChatSession"),
  followChatStream: jest.fn(),
  refreshChatSession: jest.fn(),
}));
jest.mock("@/lib/chat/sessionReadiness", () => ({
  fetchSettledChatSession: jest.fn(),
  readChatSessionStatus: jest.fn().mockResolvedValue({ is_processing: false }),
  waitForChatResponseEnd: jest.fn(),
}));

const mockIntegrations: { current: MemberIntegration[] } = { current: [] };
const mockReread: { current: () => void } = { current: () => {} };
jest.mock("@/lib/integrations/hooks", () => ({
  ...jest.requireActual<typeof import("@/lib/integrations/hooks")>(
    "@/lib/integrations/hooks"
  ),
  // The card reads the list again when `mockReread` runs, as after a sign-in.
  useMemberIntegrations: () => {
    const [, reread] = jest
      .requireActual("react")
      .useReducer((count: number) => count + 1, 0);
    mockReread.current = reread;
    return { data: mockIntegrations.current };
  },
}));
const mockRead: { current: () => Promise<unknown> } = {
  current: async () => mockIntegrations.current,
};
jest.mock("@/lib/fetcher", () => ({
  ...jest.requireActual("@/lib/fetcher"),
  errorHandlingFetcher: () => mockRead.current(),
}));
// One function, as SWR gives: a new one each render would rerun the read.
// As in SWR, a call with no read gives the cached list, also after a failure.
const mockMutate = jest.fn(
  async (_key: string, read?: () => Promise<unknown>) =>
    read ? read() : mockIntegrations.current
);
jest.mock("swr", () => ({
  ...jest.requireActual("swr"),
  useSWRConfig: () => ({ mutate: mockMutate }),
}));

let fetchSpy: jest.SpyInstance;
beforeEach(() => {
  useToolRequestUi.setState({
    submittingQuestions: new Set(),
    questionErrors: new Map(),
  });
  mockIntegrations.current = [makeMemberIntegration()];
  mockRead.current = async () => mockIntegrations.current;
  useChatSessionStore.setState({
    sessions: new Map(),
    currentSessionId: "session",
  });
  jest.mocked(followChatStream).mockReset();
  fetchSpy = jest.spyOn(global, "fetch").mockImplementation(
    async () =>
      new Response(
        JSON.stringify({
          question_request_id: "offer-1",
          answered_question_request_ids: ["offer-1"],
          continuation: null,
        }),
        { status: 200 }
      )
  );
});
afterEach(() => jest.restoreAllMocks());

/** The card's visible title: the live region also announces its text. */
function cardTitle(text: string): HTMLElement {
  const [title, ...others] = screen
    .getAllByText(text)
    .filter((element) => !element.closest('[role="status"]'));
  if (!title || others.length > 0) {
    throw new Error(`Expected one visible title "${text}"`);
  }
  return title;
}

const LINEAR: ConnectTarget = {
  integration_id: 1,
  proactive: false,
  name: "Linear",
  needs_admin: false,
  scopes: [],
};

function renderCard(target: ConnectTarget | "chrome" | "sandbox" = LINEAR) {
  const browser = typeof target === "string";
  const request: ToolQuestionRequest = {
    type: "tool_question_request",
    question_request_id: "offer-1",
    tool_call_id: "call-1",
    agent_name: null,
    questions: [
      {
        id: browser ? "browser_switch" : "connect",
        header: browser ? "Browser" : "Connect",
        question: browser ? "Check the order." : `Connect ${target.name}?`,
        options: [
          { label: browser ? "Switch" : "Connect", description: "" },
          { label: "Not now", description: "" },
        ],
        multi_select: false,
        ...(browser ? { browser_switch: target } : { connect: target }),
      },
    ],
  };
  if (browser)
    return render(<ToolBrowserSwitchCard request={request} target={target} />);
  return render(<ToolConnectCard request={request} target={target} />);
}

/** The option labels of each answer that the card sent. */
function sentAnswers(): string[][] {
  return fetchSpy.mock.calls
    .filter(([url]) => String(url).includes("/question-requests/offer-1/"))
    .map(([, init]) =>
      JSON.parse(String((init as RequestInit).body)).answers.map(
        (answer: { option_labels: string[] }) => answer.option_labels
      )
    )
    .flat();
}

const CONNECTED = {
  status: {
    state: "connected" as const,
    reason: null,
    uses_organization_connection: false,
  },
  access: makeAccess({ state: "connected", reason: null }),
};

test("the card answers Connect once it sees the sign-in", async () => {
  renderCard();
  expect(cardTitle("Onyx suggests connecting Linear")).toBeVisible();
  expect(
    screen.getByText(
      "Connect Linear to use it in this chat. The response goes on while you decide."
    )
  ).toBeInTheDocument();
  await screen.findByRole("button", { name: "Connect Linear" });
  expect(sentAnswers()).toEqual([]);
  mockIntegrations.current = [makeMemberIntegration(CONNECTED)];
  act(() => mockReread.current());
  await waitFor(() => expect(sentAnswers()).toEqual([["Connect"]]));
});

test("an app that is connected when the card shows answers Connect on a click", async () => {
  const user = setupUser();
  mockIntegrations.current = [makeMemberIntegration(CONNECTED)];
  renderCard();
  const connect = await screen.findByRole("button", { name: "Connect" });
  expect(sentAnswers()).toEqual([]);
  await user.click(connect);
  await waitFor(() => expect(sentAnswers()).toEqual([["Connect"]]));
});

test("Not now answers that the user did not connect the app", async () => {
  const user = setupUser();
  renderCard();
  await user.click(await screen.findByRole("button", { name: "Not now" }));
  await waitFor(() => expect(sentAnswers()).toEqual([["Not now"]]));
});

test("a refused answer shows its reason on the card", async () => {
  const logged = jest.spyOn(console, "error").mockImplementation(() => {});
  fetchSpy.mockImplementation(
    async () =>
      new Response(
        JSON.stringify({ detail: "This chat does not use Linear" }),
        {
          status: 400,
        }
      )
  );
  renderCard();
  await screen.findByRole("button", { name: "Connect Linear" });
  mockIntegrations.current = [makeMemberIntegration(CONNECTED)];
  act(() => mockReread.current());
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "This chat does not use Linear"
  );
  expect(logged).toHaveBeenCalled();
});

test("after a refused sign-in answer, Connect answers again", async () => {
  jest.spyOn(console, "error").mockImplementation(() => {});
  const accept = fetchSpy.getMockImplementation()!;
  fetchSpy.mockImplementationOnce(
    async () =>
      new Response(JSON.stringify({ detail: "Another run is in progress" }), {
        status: 400,
      })
  );
  const user = setupUser();
  renderCard();
  await screen.findByRole("button", { name: "Connect Linear" });
  mockIntegrations.current = [makeMemberIntegration(CONNECTED)];
  act(() => mockReread.current());
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Another run is in progress"
  );
  fetchSpy.mockImplementation(accept);
  await user.click(screen.getByRole("button", { name: "Connect" }));
  await waitFor(() =>
    expect(sentAnswers()).toEqual([["Connect"], ["Connect"]])
  );
});

test("an offer that asks for more scopes names them", async () => {
  renderCard({ ...LINEAR, scopes: ["issues:write", "comments:write"] });
  await act(async () => {});
  expect(
    screen.getByText(
      "Reconnect Linear so that it can also use: issues:write, comments:write. The response goes on while you decide."
    )
  ).toBeInTheDocument();
});

test("an offer of an app that only an admin can make available says so", async () => {
  mockIntegrations.current = [
    makeMemberIntegration({
      access: makeAccess({ state: "not_available", reason: "no_access" }),
    }),
  ];
  renderCard({ ...LINEAR, needs_admin: true });
  expect(
    screen.getByText("Ask your admin to make Linear available to you.")
  ).toBeInTheDocument();
  // The status read that would show the sign-in button.
  await act(async () => {});
  expect(
    screen.queryByRole("button", { name: "Connect Linear" })
  ).not.toBeInTheDocument();
});

test("an admin who manages an unavailable app gets Manage, not Ask your admin", async () => {
  mockIntegrations.current = [
    makeMemberIntegration({
      access: makeAccess({
        state: "not_available",
        reason: "no_access",
        can_manage: true,
      }),
    }),
  ];
  renderCard({ ...LINEAR, needs_admin: true });
  expect(await screen.findByRole("link", { name: "Manage" })).toHaveAttribute(
    "href",
    "/admin/integrations/1"
  );
  expect(
    screen.getByText("You manage Linear. Make it available in its settings.")
  ).toBeInTheDocument();
});

test("a shared sign-in that only an admin makes says so once and has no link", async () => {
  mockIntegrations.current = [
    makeMemberIntegration({
      auth_mode: "shared",
      access: makeAccess({
        state: "not_available",
        reason: "organization_not_connected",
      }),
    }),
  ];
  renderCard({ ...LINEAR, needs_admin: true });
  // The status read that would show the button's reason line.
  await act(async () => {});
  expect(
    screen.getByText("Ask your admin to make Linear available to you.")
  ).toBeInTheDocument();
  expect(screen.queryByText("Ask your admin to fix this.")).toBeNull();
  expect(screen.queryByRole("link", { name: "Connect" })).toBeNull();
});

test("an offer to sign in again says Reconnect", async () => {
  mockIntegrations.current = [
    makeMemberIntegration({
      access: makeAccess({ state: "not_connected", reason: "sign_in_expired" }),
    }),
  ];
  renderCard();
  expect(
    await screen.findByRole("button", { name: "Reconnect Linear" })
  ).toHaveTextContent("Reconnect");
  expect(
    screen.getByText(
      "Reconnect Linear to use it in this chat. The response goes on while you decide."
    )
  ).toBeInTheDocument();
});

test("an app that left the user's list links to its page", async () => {
  mockIntegrations.current = [];
  renderCard();
  expect(await screen.findByRole("link", { name: "Connect" })).toHaveAttribute(
    "href",
    "/app/customize/integrations/1"
  );
});

test("a failed status read offers a retry", async () => {
  mockRead.current = async () => {
    throw new Error("offline");
  };
  const user = setupUser();
  renderCard();
  expect(
    await screen.findByText("Could not check the connection.")
  ).toBeInTheDocument();
  mockRead.current = async () => mockIntegrations.current;
  await user.click(screen.getByRole("button", { name: "Try again" }));
  expect(
    await screen.findByRole("button", { name: "Connect Linear" })
  ).toBeInTheDocument();
});

test.each([
  ["chrome", "Switch and continue", "Switch", null],
  ["sandbox", "Switch and continue", "Switch", "sandbox"],
  ["chrome", "Not now", "Not now", "sandbox"],
] as const)("%s offer sends %s once", async (target, name, label, saved) => {
  const user = setupUser();
  mockMutate.mockClear();
  keepUnsavedChrome("session", "sandbox");
  renderCard(target);
  expect(
    cardTitle(
      target === "chrome"
        ? "Onyx wants to use your Chrome"
        : "Onyx wants to use the sandbox browser"
    )
  ).toBeVisible();
  expect(screen.getByText("Check the order.")).toBeVisible();
  await user.click(screen.getByRole("button", { name }));
  expect(sentAnswers()).toEqual([[label]]);
  expect(
    JSON.parse(fetchSpy.mock.calls[0][1].body).answers[0].question_id
  ).toBe("browser_switch");
  expect(unsavedChrome("session")).toBe(saved);
  expect(
    mockMutate.mock.calls.some(
      ([key]) => key === SWR_KEYS.chatChromeBrowser("session")
    )
  ).toBe(label === "Switch");
});

test("a failed switch preserves the choice and allows a single retry", async () => {
  const user = setupUser();
  jest.spyOn(console, "error").mockImplementation(() => {});
  keepUnsavedChrome("session", "sandbox");
  fetchSpy.mockResolvedValueOnce(
    new Response(JSON.stringify({ detail: "Chrome disconnected" }), {
      status: 400,
    })
  );
  const button = () =>
    screen.getByRole("button", { name: "Switch and continue" });
  const first = renderCard("chrome");
  await user.click(button());
  first.unmount();
  const retry = renderCard("chrome");
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Chrome disconnected"
  );
  expect(unsavedChrome("session")).toBe("sandbox");
  const { promise, resolve } = Promise.withResolvers<Response>();
  fetchSpy.mockReturnValueOnce(promise);
  await user.click(button());
  retry.unmount();
  renderCard("chrome");
  expect(button()).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "Not now" }));
  resolve(new Response(JSON.stringify({ continuation: null })));
  await waitFor(() => expect(unsavedChrome("session")).toBeNull());
  expect(sentAnswers()).toEqual([["Switch"], ["Switch"]]);
});

test("an expired offer cannot discard a saved choice", async () => {
  const user = setupUser();
  keepUnsavedChrome("session", "sandbox");
  fetchSpy.mockResolvedValueOnce(new Response("{}", { status: 409 }));
  renderCard("chrome");
  await user.click(screen.getByRole("button", { name: "Switch and continue" }));
  expect(useToolRequestUi.getState().localAnswers.get("offer-1")?.kind).toBe(
    "closed"
  );
  expect(unsavedChrome("session")).toBe("sandbox");
});
