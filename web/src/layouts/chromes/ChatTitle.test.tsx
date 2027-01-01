import { render, screen, setupUser } from "@tests/setup/test-utils";
import ChatTitle from "@/layouts/chromes/ChatTitle";
import type { MinimalAgent } from "@/lib/agents/types";

const onyx = { id: 0, name: "Onyx" } as MinimalAgent;
const budget = { id: 5, name: "Budget" } as MinimalAgent;
const travel = { id: 6, name: "Travel" } as MinimalAgent;

let mockSessionAgent: MinimalAgent = onyx;
const mockOpenAgent = jest.fn();
let mockSession: { id: string; name: string } | null;

jest.mock("@/lib/agents/hooks", () => ({
  useActiveAgent: () => mockSessionAgent,
  // The open subagent's agent, for its crumb; no subagent is open here.
  useAgent: () => ({ agent: null }),
}));
jest.mock("@/lib/navigation/hooks", () => ({
  useAppPosition: () => ({
    openAgent: mockOpenAgent,
    linkToProject: () => ({ href: "/app?projectId=1" }),
  }),
}));
jest.mock("@/hooks/useChatSessions", () => ({
  __esModule: true,
  default: () => ({ currentChatSession: mockSession }),
}));
jest.mock("@/lib/projects/hooks", () => ({ useActiveProject: () => null }));
jest.mock("@/lib/chat/hooks", () => ({
  useChatSubagents: () => ({ agents: [] }),
}));
jest.mock("@/lib/chat/subagents", () => ({
  subagentName: (path: string) => path,
  useSubagentNavigation: () => ({ shownId: null, hrefFor: () => "/app" }),
}));
jest.mock("@/refresh-components/avatars/AgentAvatar", () => ({
  __esModule: true,
  default: () => <span />,
}));

beforeEach(() => {
  mockSession = { id: "chat-1", name: "Trip plan" };
  mockSessionAgent = onyx;
  mockOpenAgent.mockClear();
});

function titleText() {
  return screen.getByText("Trip plan").closest("div")?.parentElement
    ?.textContent;
}

test("a chat that Onyx answers shows only the chat name", () => {
  render(<ChatTitle sessionId="chat-1" />);
  expect(screen.getByText("Trip plan")).toBeInTheDocument();
  expect(screen.queryByTestId("chat-title-agent")).not.toBeInTheDocument();
});

test("the title names the chat's agent before the chat", () => {
  mockSessionAgent = budget;
  const view = render(<ChatTitle sessionId="chat-1" />);
  expect(screen.getByTestId("chat-title-agent")).toHaveTextContent("Budget");
  expect(titleText()).toMatch(/Budget.*\/.*Trip plan/);

  mockSessionAgent = travel;
  view.rerender(<ChatTitle sessionId="chat-1" />);
  expect(screen.getByTestId("chat-title-agent")).toHaveTextContent("Travel");
});

test.each([
  ["an unnamed chat shows its agent alone", { id: "chat-1", name: "" }],
  ["a chat that Recents has not loaded still names its agent", null],
])("%s", (_, session) => {
  mockSession = session;
  mockSessionAgent = budget;
  render(<ChatTitle sessionId="chat-1" />);
  expect(screen.getByTestId("chat-title-agent")).toHaveTextContent("Budget");
});

test("the chat's own agent offers a new chat", async () => {
  mockSessionAgent = budget;
  const user = setupUser();
  render(<ChatTitle sessionId="chat-1" />);

  await user.click(screen.getByTestId("chat-title-agent"));
  await user.click(
    await screen.findByRole("menuitem", { name: "New Chat with Budget" })
  );
  expect(mockOpenAgent).toHaveBeenCalledWith(budget.id);
});
