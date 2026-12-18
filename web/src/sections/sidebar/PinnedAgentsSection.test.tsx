import { render, screen } from "@tests/setup/test-utils";
import { SidebarStateProvider } from "@opal/layouts";
import type { MinimalAgent } from "@/lib/agents/types";
import { agents } from "@/lib/dev/catalogExamples";
import PinnedAgentsSection from "@/sections/sidebar/PinnedAgentsSection";

const [example] = agents;
if (!example) throw new Error("The local examples have no agent.");
const agent = (id: number, name: string): MinimalAgent => ({
  ...example,
  owner: null,
  owner_group: null,
  id,
  name,
});
const [assistant, first, second, current] = [
  agent(0, "Assistant"),
  agent(11, "First"),
  agent(12, "Second"),
  agent(13, "Current"),
];

let mockPinned: MinimalAgent[] = [];
let mockActive: MinimalAgent | undefined;

jest.mock("@/lib/agents/hooks", () => ({
  useActiveAgent: () => mockActive,
  usePinnedAgents: () => ({
    pinnedAgents: mockPinned,
    updatePinnedAgents: jest.fn(),
    togglePinnedAgent: jest.fn(),
    canWritePins: true,
    isLoading: false,
  }),
}));

jest.mock("@/lib/navigation/hooks", () => ({
  useAppPosition: () => ({
    agent: () => null,
    isAgent: () => false,
    isNewSession: () => true,
    isChat: () => false,
    isSharedChat: () => false,
    linkToAgent: (id: number) => ({ href: `/app?agentId=${id}` }),
  }),
}));

function rowNames(pinned: MinimalAgent[], active?: MinimalAgent) {
  mockPinned = pinned;
  mockActive = active;
  render(
    <SidebarStateProvider>
      <PinnedAgentsSection sensors={[]} />
    </SidebarStateProvider>
  );
  return screen
    .queryAllByTestId("PinnedAgentRow")
    .map((row) => row.textContent);
}

test.each([
  [
    "hides the Assistant",
    [assistant, first, second],
    undefined,
    ["First", "Second"],
  ],
  [
    "adds an unpinned current agent last",
    [second, first],
    current,
    ["Second", "First", "Current"],
  ],
  [
    "keeps a pinned current agent in place",
    [first, second],
    first,
    ["First", "Second"],
  ],
  ["shows nothing with no pins", [], assistant, []],
])("%s", (_, pinned, active, names) => {
  expect(rowNames(pinned, active)).toEqual(
    names.map((name) => expect.stringContaining(name))
  );
  expect(screen.queryByTestId("AppSidebar/pinned-agents") !== null).toBe(
    names.length > 0
  );
});
