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
import { requestBody } from "@tests/setup/integrationTestUtils";
import ToolQuestionCard from "@/lib/timeline/chat/message/messageComponents/ToolQuestionCard";
import { useToolRequestUi } from "@/lib/chat/toolApprovals";
import {
  PacketType,
  type ConnectTarget,
  type ToolQuestionRequest,
} from "@/app/app/services/streamingModels";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import { followChatStream } from "@/lib/chat/settleChatSession";
import type { MemberIntegration } from "@/lib/integrations/types";

jest.mock("@/lib/chat/settleChatSession", () => ({
  ...jest.requireActual("@/lib/chat/settleChatSession"),
  followChatStream: jest.fn(),
}));
jest.mock("@/lib/chat/sessionReadiness", () => ({
  fetchSettledChatSession: jest.fn(),
  readChatSessionStatus: jest.fn(),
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
const mockMutate = async (_key: string, read?: () => Promise<unknown>) =>
  read ? read() : mockIntegrations.current;
jest.mock("swr", () => ({
  ...jest.requireActual("swr"),
  useSWRConfig: () => ({ mutate: mockMutate }),
}));

const request: ToolQuestionRequest = {
  type: PacketType.TOOL_QUESTION_REQUEST,
  agent_name: null,
  question_request_id: "connect-1",
  tool_call_id: "call-1",
  questions: [
    {
      id: "connect",
      header: "Connect",
      question: "Connect Linear to continue.",
      options: [
        { label: "Connect", description: "Sign in to Linear." },
        { label: "Not now", description: "Continue without Linear." },
      ],
      multi_select: false,
      connect: { integration_id: 1, name: "Linear" },
    },
  ],
};

/** The card as the dock shows it: an answered request leaves the dock. */
function Harness({ connect }: { connect?: ConnectTarget }) {
  const answered = useToolRequestUi((state) =>
    state.localAnswers.has(request.question_request_id)
  );
  const [question] = request.questions;
  if (answered) return null;
  return (
    <ToolQuestionCard
      request={
        connect && question
          ? { ...request, questions: [{ ...question, connect }] }
          : request
      }
    />
  );
}

/** The answers that the card posted for the request. */
function posted(fetchSpy: jest.SpyInstance): unknown {
  return requestBody(
    fetchSpy,
    "POST",
    "/api/chat/question-requests/connect-1/answers"
  );
}

function answered() {
  return jest.spyOn(global, "fetch").mockImplementation(
    async () =>
      new Response(
        JSON.stringify({
          question_request_id: "connect-1",
          continuation: { stream_id: 900, response_ids: [82] },
        }),
        { status: 200 }
      )
  );
}

beforeEach(() => {
  mockIntegrations.current = [makeMemberIntegration()];
  mockRead.current = async () => mockIntegrations.current;
  useToolRequestUi.setState({
    localStatuses: new Map(),
    localAnswers: new Map(),
    nudge: null,
  });
  useChatSessionStore.setState({
    sessions: new Map(),
    currentSessionId: "session",
  });
  jest.mocked(followChatStream).mockReset();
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

test("a connect request shows the connect card, not the agent's options", async () => {
  render(<Harness />);
  expect(cardTitle("Onyx wants to connect Linear")).toBeVisible();
  expect(
    screen.getByText("The response continues when you connect.")
  ).toBeInTheDocument();
  expect(
    await screen.findByRole("button", { name: "Connect Linear" })
  ).toBeInTheDocument();
  expect(screen.queryByRole("radio")).not.toBeInTheDocument();
});

test("a multi-model answer's request names its model", async () => {
  render(<ToolQuestionCard request={request} requester="GPT-5" />);
  expect(cardTitle("GPT-5 wants to connect Linear")).toBeVisible();
  await screen.findByRole("button", { name: "Connect Linear" });
});

test("a request that only an admin can fix offers no sign-in", async () => {
  mockIntegrations.current = [
    makeMemberIntegration({
      access: makeAccess({ state: "not_available", reason: "no_access" }),
    }),
  ];
  render(
    <Harness
      connect={{ integration_id: 1, name: "Linear", needs_admin: true }}
    />
  );
  expect(cardTitle("Onyx wants to connect Linear")).toBeVisible();
  expect(
    screen.getByText(/^An admin must set it up, turn it on, or give you access/)
  ).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Not now" })).toBeInTheDocument();
  // The status read that would show the sign-in button.
  await act(async () => {});
  expect(
    screen.queryByRole("button", { name: "Connect Linear" })
  ).not.toBeInTheDocument();
});

test("an admin card offers the sign-in once the integration needs only the user's", async () => {
  // An admin gave access again; the user's own sign-in is missing.
  render(
    <Harness
      connect={{ integration_id: 1, name: "Linear", needs_admin: true }}
    />
  );
  expect(
    await screen.findByRole("button", { name: "Connect Linear" })
  ).toBeInTheDocument();
});

test("an unavailable integration offers no Continue, though its sign-in works", async () => {
  mockIntegrations.current = [
    makeMemberIntegration({
      status: {
        state: "connected",
        reason: null,
        uses_organization_connection: false,
      },
      access: makeAccess({ state: "not_available", reason: "no_access" }),
    }),
  ];
  render(
    <Harness
      connect={{ integration_id: 1, name: "Linear", needs_admin: true }}
    />
  );
  await act(async () => {});
  expect(screen.getByRole("button", { name: "Not now" })).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Continue" })
  ).not.toBeInTheDocument();
});

/** The class that sets an Opal button's height. */
function heightClass(button: HTMLElement): string | undefined {
  return [...button.classList].find((name) => name.startsWith("h-"));
}

test("Connect has the height of Not now and the prominence of Continue", async () => {
  render(<Harness />);
  const connect = await screen.findByRole("button", { name: "Connect Linear" });
  expect(heightClass(connect)).toBeDefined();
  expect(heightClass(connect)).toBe(
    heightClass(screen.getByRole("button", { name: "Not now" }))
  );
  expect(connect).toHaveAttribute("data-interactive-prominence", "primary");
});

test("Not now answers the request and follows the response", async () => {
  const fetchSpy = answered();
  const user = setupUser();
  render(<Harness />);
  await user.click(screen.getByRole("button", { name: "Not now" }));
  await waitFor(() => expect(followChatStream).toHaveBeenCalled());
  expect(posted(fetchSpy)).toEqual({
    answers: [
      { question_id: "connect", option_labels: ["Not now"], user_note: null },
    ],
  });
  // The request leaves the dock; the step says how it ended.
  expect(screen.queryByTestId("tool-connect-card")).not.toBeInTheDocument();
});

test("the response continues once the integration becomes connected", async () => {
  const fetchSpy = answered();
  render(<Harness />);
  await screen.findByRole("button", { name: "Connect Linear" });
  // The status read after the card showed must land before the sign-in.
  await act(async () => {});
  mockIntegrations.current = [
    makeMemberIntegration({
      status: {
        state: "connected",
        reason: null,
        uses_organization_connection: false,
      },
      access: makeAccess({ state: "connected", reason: null }),
    }),
  ];
  act(() => mockReread.current());
  await waitFor(() => expect(followChatStream).toHaveBeenCalledTimes(1));
  expect(posted(fetchSpy)).toEqual({
    answers: [
      { question_id: "connect", option_labels: ["Connect"], user_note: null },
    ],
  });
});

test("a sign-in that already works waits for the user's Continue", async () => {
  const fetchSpy = answered();
  mockIntegrations.current = [
    makeMemberIntegration({
      status: {
        state: "connected",
        reason: null,
        uses_organization_connection: false,
      },
      access: makeAccess({ state: "connected", reason: null }),
    }),
  ];
  const user = setupUser();
  render(<Harness />);
  const proceed = await screen.findByRole("button", { name: "Continue" });
  expect(fetchSpy).not.toHaveBeenCalled();
  await user.click(proceed);
  await waitFor(() => expect(followChatStream).toHaveBeenCalledTimes(1));
  expect(posted(fetchSpy)).toEqual({
    answers: [
      { question_id: "connect", option_labels: ["Connect"], user_note: null },
    ],
  });
});

test("a working sign-in offers Continue whatever the user's on/off choice", async () => {
  // Another agent than the default one uses the integration though the user
  // turned it off.
  mockIntegrations.current = [
    makeMemberIntegration({
      status: {
        state: "connected",
        reason: null,
        uses_organization_connection: false,
      },
      access: makeAccess({
        reason: "turned_off",
        user_choice: false,
        user_enabled: false,
      }),
    }),
  ];
  render(<Harness />);
  expect(
    await screen.findByRole("button", { name: "Continue" })
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Connect Linear" })
  ).not.toBeInTheDocument();
});

test("a Continue that the server refuses reads the status again", async () => {
  jest.spyOn(console, "error").mockImplementation(() => {});
  jest.spyOn(global, "fetch").mockImplementation(
    async () =>
      new Response(JSON.stringify({ detail: "Linear is not connected" }), {
        status: 400,
      })
  );
  mockIntegrations.current = [
    makeMemberIntegration({
      status: {
        state: "connected",
        reason: null,
        uses_organization_connection: false,
      },
      access: makeAccess({ state: "connected", reason: null }),
    }),
  ];
  const user = setupUser();
  render(<Harness />);
  const proceed = await screen.findByRole("button", { name: "Continue" });
  // Only a new read shows that the sign-in stopped working.
  mockRead.current = async () => {
    mockIntegrations.current = [
      makeMemberIntegration({
        status: {
          state: "needs_reconnect",
          reason: "The sign-in expired.",
          uses_organization_connection: false,
        },
        access: makeAccess({
          state: "not_connected",
          reason: "sign_in_expired",
        }),
      }),
    ];
    return mockIntegrations.current;
  };
  await user.click(proceed);
  expect(
    await screen.findByRole("button", { name: "Connect Linear" })
  ).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Continue" })).toBeNull();
  expect(screen.getByRole("alert")).toHaveTextContent(
    "Linear is not connected"
  );
  expect(followChatStream).not.toHaveBeenCalled();
});

test("Not now does not wait for the status read after a refused Continue", async () => {
  jest.spyOn(console, "error").mockImplementation(() => {});
  jest.spyOn(global, "fetch").mockImplementation(
    async () =>
      new Response(JSON.stringify({ detail: "Linear is not connected" }), {
        status: 400,
      })
  );
  mockIntegrations.current = [
    makeMemberIntegration({
      status: {
        state: "connected",
        reason: null,
        uses_organization_connection: false,
      },
      access: makeAccess({ state: "connected", reason: null }),
    }),
  ];
  const user = setupUser();
  render(<Harness />);
  const proceed = await screen.findByRole("button", { name: "Continue" });
  // The read does not end.
  mockRead.current = () => new Promise(() => {});
  await user.click(proceed);
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Linear is not connected"
  );
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "Not now" })).toBeEnabled()
  );
});

test("a sign-in that only an admin makes says so and has no link", async () => {
  mockIntegrations.current = [
    makeMemberIntegration({
      auth_mode: "shared",
      access: makeAccess({
        state: "not_available",
        reason: "organization_not_connected",
      }),
    }),
  ];
  render(<Harness />);
  expect(
    await screen.findByText("Ask your admin to fix this.")
  ).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "Connect" })).toBeNull();
  expect(screen.getByRole("button", { name: "Not now" })).toBeInTheDocument();
});

test("an integration that left the user's list links to its page", async () => {
  mockIntegrations.current = [];
  render(<Harness />);
  expect(await screen.findByRole("link", { name: "Connect" })).toHaveAttribute(
    "href",
    "/app/customize/integrations/1"
  );
});

test("a failed status read offers a retry, not a stale Continue", async () => {
  mockIntegrations.current = [
    makeMemberIntegration({
      status: {
        state: "connected",
        reason: null,
        uses_organization_connection: false,
      },
      access: makeAccess({ state: "connected", reason: null }),
    }),
  ];
  mockRead.current = async () => {
    throw new Error("offline");
  };
  const user = setupUser();
  render(<Harness />);
  expect(
    await screen.findByText("Could not check the connection.")
  ).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Continue" })).toBeNull();
  mockRead.current = async () => mockIntegrations.current;
  await user.click(screen.getByRole("button", { name: "Try again" }));
  expect(
    await screen.findByRole("button", { name: "Continue" })
  ).toBeInTheDocument();
});

test("a sign-in that lands while Not now is sent does not send Connect", async () => {
  let finish: (response: Response) => void = () => {};
  const fetchSpy = jest
    .spyOn(global, "fetch")
    .mockImplementation(
      () => new Promise<Response>((resolve) => (finish = resolve))
    );
  const user = setupUser();
  render(<Harness />);
  await screen.findByRole("button", { name: "Connect Linear" });
  await act(async () => {});
  await user.click(screen.getByRole("button", { name: "Not now" }));
  mockIntegrations.current = [
    makeMemberIntegration({
      status: {
        state: "connected",
        reason: null,
        uses_organization_connection: false,
      },
      access: makeAccess({ state: "connected", reason: null }),
    }),
  ];
  act(() => mockReread.current());
  await act(async () => {});
  expect(fetchSpy).toHaveBeenCalledTimes(1);
  await act(async () =>
    finish(
      new Response(
        JSON.stringify({
          question_request_id: "connect-1",
          continuation: null,
        }),
        { status: 200 }
      )
    )
  );
});
