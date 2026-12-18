import { render, screen } from "@tests/setup/test-utils";
import { SidebarStateProvider } from "@opal/layouts";
import type { MinimalAgent } from "@/lib/agents/types";
import { agents } from "@/lib/dev/catalogExamples";
import PinnedAgentsSection, {
  buildVisibleAgents,
} from "@/sections/sidebar/PinnedAgentsSection";

const [example] = agents;
if (!example) throw new Error("The local examples have no agent.");
const base: MinimalAgent = { ...example, owner: null, owner_group: null };

function agent(id: number, name: string): MinimalAgent {
  return { ...base, id, name };
}

const assistant = agent(0, "Assistant");
const first = agent(11, "First");
const second = agent(12, "Second");
const current = agent(13, "Current");

let mockPinned: MinimalAgent[] = [];
let mockActive: MinimalAgent | undefined;
let mockLoading = false;

jest.mock("@/lib/agents/hooks", () => ({
  useAgents: () => ({ isLoading: mockLoading }),
  useActiveAgent: () => mockActive,
  usePinnedAgents: () => ({
    pinnedAgents: mockPinned,
    updatePinnedAgents: jest.fn(),
    togglePinnedAgent: jest.fn(),
    canWritePins: true,
    isLoading: mockLoading,
  }),
}));

jest.mock("@/lib/navigation/hooks", () => ({
  useAppPosition: () => ({
    agent: () => null,
    isAgent: () => false,
    isNewSession: () => true,
    isChat: () => false,
    isSharedChat: () => false,
    linkToAgent: (id: number) => ({
      href: `/app?agentId=${id}`,
      onClick: jest.fn(),
    }),
  }),
}));

afterEach(() => {
  mockPinned = [];
  mockActive = undefined;
  mockLoading = false;
});

function renderSection() {
  return render(
    <SidebarStateProvider>
      <PinnedAgentsSection sensors={[]} />
    </SidebarStateProvider>
  );
}

describe("buildVisibleAgents", () => {
  test("lists the pins without the Assistant", () => {
    expect(buildVisibleAgents([assistant, first, second], undefined)).toEqual([
      [first, second],
      false,
    ]);
  });

  test("adds an unpinned current agent at the end", () => {
    expect(buildVisibleAgents([first], current)).toEqual([
      [first, current],
      false,
    ]);
  });

  test("keeps a pinned current agent in its place", () => {
    expect(buildVisibleAgents([first, second], first)).toEqual([
      [first, second],
      true,
    ]);
  });
});

test("hides the section with no pins and no current agent", () => {
  mockActive = assistant;
  renderSection();
  expect(screen.queryByTestId("AppSidebar/pinned-agents")).toBeNull();
});

test("shows the pins in order, then the unpinned current agent, as chat links", () => {
  mockPinned = [second, first];
  mockActive = current;
  renderSection();
  expect(screen.getByText("Pinned Agents")).toBeInTheDocument();
  const rows = screen.getAllByTestId("PinnedAgentRow");
  expect(rows).toHaveLength(3);
  ["Second", "First", "Current"].forEach((name, index) =>
    expect(rows[index]).toHaveTextContent(name)
  );
  expect(screen.getAllByRole("link")[0]).toHaveAttribute(
    "href",
    "/app?agentId=12"
  );
});
