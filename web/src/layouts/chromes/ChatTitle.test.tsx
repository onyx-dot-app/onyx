import { render, screen, setupUser } from "@tests/setup/test-utils";
import ChatTitle from "@/layouts/chromes/ChatTitle";
import type { MinimalAgent } from "@/lib/agents/types";

const onyx = { id: 0, name: "Onyx" } as MinimalAgent;
const budget = { id: 5, name: "Budget" } as MinimalAgent;
const travel = { id: 6, name: "Travel" } as MinimalAgent;

let mockSessionAgent: MinimalAgent = onyx;
let mockChipAgent: MinimalAgent | undefined;
const mockSetAgentChip = jest.fn((_key: string | null, id: number | null) => {
  mockChipAgent = [budget, travel].find((agent) => agent.id === id);
});
const mockOpenAgent = jest.fn();

jest.mock("@/lib/agents/hooks", () => ({
  useActiveAgent: () => mockChipAgent ?? mockSessionAgent,
  useAgentChip: () => ({
    key: "chat-1",
    agent: mockChipAgent,
    chosen: true,
  }),
  setAgentChip: (key: string | null, id: number | null) =>
    mockSetAgentChip(key, id),
  // The open subagent's agent, for its crumb; no subagent is open here.
  useAgent: () => ({ agent: null }),
}));
jest.mock("@/lib/navigation/hooks", () => ({
  useAppPosition: () => ({
    openAgent: mockOpenAgent,
    linkToProject: () => ({ href: "/app?projectId=1" }),
  }),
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
  mockSessionAgent = onyx;
  mockChipAgent = undefined;
  mockSetAgentChip.mockClear();
  mockOpenAgent.mockClear();
});

function titleText() {
  return screen.getByText("Trip plan").closest("div")?.parentElement
    ?.textContent;
}

test("a chat that Onyx answers shows only the chat name", () => {
  render(<ChatTitle sessionId="chat-1" title="Trip plan" />);
  expect(screen.getByText("Trip plan")).toBeInTheDocument();
  expect(screen.queryByTestId("chat-title-agent")).not.toBeInTheDocument();
});

test("the title names the chat's agent before the chat, and follows an @ handoff", () => {
  mockChipAgent = budget;
  const view = render(<ChatTitle sessionId="chat-1" title="Trip plan" />);
  expect(screen.getByTestId("chat-title-agent")).toHaveTextContent("Budget");
  expect(titleText()).toMatch(/Budget.*\/.*Trip plan/);

  mockChipAgent = travel;
  view.rerender(<ChatTitle sessionId="chat-1" title="Trip plan" />);
  expect(screen.getByTestId("chat-title-agent")).toHaveTextContent("Travel");
});

test("an unnamed chat shows its agent alone", () => {
  mockChipAgent = budget;
  render(<ChatTitle sessionId="chat-1" title="" />);
  expect(screen.getByTestId("chat-title-agent")).toHaveTextContent("Budget");
});

test("Stop Using returns the title to the chat name", async () => {
  mockChipAgent = budget;
  const user = setupUser();
  const view = render(<ChatTitle sessionId="chat-1" title="Trip plan" />);

  await user.click(screen.getByTestId("chat-title-agent"));
  await user.click(
    await screen.findByRole("menuitem", { name: "Stop Using Budget" })
  );
  expect(mockSetAgentChip).toHaveBeenCalledWith("chat-1", null);

  view.rerender(<ChatTitle sessionId="chat-1" title="Trip plan" />);
  expect(screen.queryByTestId("chat-title-agent")).not.toBeInTheDocument();
  expect(screen.getByText("Trip plan")).toBeInTheDocument();
});

test("the chat's own agent offers a new chat but no Stop Using", async () => {
  mockSessionAgent = budget;
  const user = setupUser();
  render(<ChatTitle sessionId="chat-1" title="Trip plan" />);

  await user.click(screen.getByTestId("chat-title-agent"));
  await user.click(
    await screen.findByRole("menuitem", { name: "New Chat with Budget" })
  );
  expect(mockOpenAgent).toHaveBeenCalledWith(budget.id);
  await user.click(screen.getByTestId("chat-title-agent"));
  expect(
    screen.queryByRole("menuitem", { name: /^Stop Using/ })
  ).not.toBeInTheDocument();
});
