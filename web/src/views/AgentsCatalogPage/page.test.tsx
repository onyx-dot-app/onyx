import { flushSync } from "react-dom";
import {
  act,
  fireEvent,
  render,
  screen,
  setupUser,
} from "@tests/setup/test-utils";
import type { MinimalAgent } from "@/lib/agents/types";
import AgentsCatalogPage from "@/views/AgentsCatalogPage/page";

const mockAgents = Array.from({ length: 12 }, (_, index) => ({
  id: index + 1,
  name: `Agent ${index + 1}`,
  description: "",
  builtin_persona: false,
  is_featured: false,
  labels: [],
  owner: null,
})) as unknown as MinimalAgent[];
const mockPins = {
  pinnedAgents: [],
  togglePinnedAgent: jest.fn(),
  canWritePins: true,
};
const mockUser = { user: { id: "u1" }, permissions: [] };
const mockRowRendered = jest.fn();

jest.mock("@/lib/agents/hooks", () => ({
  useAgents: () => ({ agents: mockAgents, isLoading: false, error: null }),
  usePinnedAgents: () => mockPins,
}));
jest.mock("@/providers/UserProvider", () => ({ useUser: () => mockUser }));
jest.mock("@/lib/agents/components", () => ({
  AgentViewer: ({ agentId }: { agentId: number | null }) =>
    agentId === null ? null : <p>{`Details of ${agentId}`}</p>,
}));
jest.mock("@/lib/agents/components/ShareAgentModal", () => ({
  ShareAgentModal: () => null,
}));
jest.mock("@/sections/agents/AgentsFilters", () => ({
  useAgentsFilters: (agents: MinimalAgent[]) => ({
    filtered: agents,
    filterButton: null,
  }),
}));
jest.mock("@/lib/navigation/hooks", () => ({
  useAppPosition: () => {
    mockRowRendered();
    return { openAgent: jest.fn() };
  },
}));
jest.mock("@/lib/tiers/hooks", () => ({ useTierAtLeast: () => false }));
jest.mock("@/refresh-components/avatars/AgentAvatar", () => ({
  __esModule: true,
  default: () => null,
}));

beforeEach(() => mockRowRendered.mockClear());

test("a search keeps the rows that still match as they are", async () => {
  const user = setupUser();
  render(<AgentsCatalogPage />);
  expect(screen.getAllByTestId("AgentRow")).toHaveLength(12);
  mockRowRendered.mockClear();

  await user.type(screen.getByRole("searchbox"), "agent 1");

  // 1, 10, 11 and 12 match. None of them rendered for the seven keys.
  expect(screen.getAllByTestId("AgentRow")).toHaveLength(4);
  expect(mockRowRendered).not.toHaveBeenCalled();
});

test("a row's menu opens the details of its own agent", async () => {
  const user = setupUser();
  render(<AgentsCatalogPage />);

  await user.click(screen.getByRole("button", { name: "More for Agent 7" }));
  await user.click(screen.getByRole("menuitem", { name: "View details" }));

  expect(screen.getByText("Details of 7")).toBeInTheDocument();
});

test("Enter moves to the first row only once the list shows the search", async () => {
  const user = setupUser();
  render(<AgentsCatalogPage />);
  const search = screen.getByRole("searchbox");

  // Both keys arrive before the deferred list renders.
  act(() => {
    fireEvent.change(search, { target: { value: "agent 7" } });
    flushSync(() => {});
    fireEvent.keyDown(search, { key: "Enter" });
  });
  expect(screen.getAllByTestId("AgentRow")).toHaveLength(1);
  expect(search).toHaveFocus();

  await user.keyboard("{Enter}");
  expect(screen.getByRole("button", { name: /^Agent 7/ })).toHaveFocus();
});
