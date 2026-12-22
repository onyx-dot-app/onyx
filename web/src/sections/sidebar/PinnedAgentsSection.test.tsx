import { KeyboardSensor, useSensor, useSensors } from "@dnd-kit/core";
import { sortableKeyboardCoordinates } from "@dnd-kit/sortable";
import { fireEvent, render, screen, waitFor } from "@tests/setup/test-utils";
import { SidebarStateProvider, toast } from "@opal/layouts";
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
const mockUpdatePins = jest.fn();
const mockTogglePin = jest.fn();
const mockLinkClick = jest.fn();
const mockOff = new Set<number>();
const mockSetEnabled = jest.fn(
  async (_id: number, _enabled: boolean) => undefined
);

jest.mock("@opal/layouts", () => ({
  ...jest.requireActual("@opal/layouts"),
  toast: { error: jest.fn() },
}));

jest.mock("@/lib/agents/svc", () => ({
  setAgentEnabled: (id: number, enabled: boolean) =>
    mockSetEnabled(id, enabled),
}));

jest.mock("@/lib/agents/hooks", () => ({
  resetNewChatChip: jest.fn(),
  useActiveAgent: () => mockActive,
  useAgentStates: () => ({
    stateOf: (id: number) => ({ persona_id: id, active: !mockOff.has(id) }),
    refresh: jest.fn(async () => undefined),
  }),
  usePinnedAgents: () => ({
    pinnedAgents: mockPinned,
    updatePinnedAgents: mockUpdatePins,
    togglePinnedAgent: mockTogglePin,
    canWritePins: true,
    isLoading: false,
  }),
}));

jest.mock("@/lib/navigation/hooks", () => ({
  useAppPosition: () => ({
    isAgent: () => false,
    isNewSession: () => true,
    isChat: () => false,
    isSharedChat: () => false,
    linkToAgent: (id: number) => ({
      href: `/app?agentId=${id}`,
      onClick: mockLinkClick,
    }),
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

function KeyboardSection() {
  const sensors = useSensors(
    useSensor(KeyboardSensor, {
      coordinateGetter: sortableKeyboardCoordinates,
    })
  );
  return <PinnedAgentsSection sensors={sensors} />;
}

test("a drag does not block a later keyboard click on a row", () => {
  mockPinned = [first, second];
  render(
    <SidebarStateProvider>
      <KeyboardSection />
    </SidebarStateProvider>
  );
  const [row] = screen.getAllByTestId("PinnedAgentRow");
  if (!row) throw new Error("No row.");
  row.focus();
  fireEvent.keyDown(row, { code: "Space" });
  fireEvent.keyDown(row, { code: "Space" });
  fireEvent.click(screen.getByRole("link", { name: /First/ }), { detail: 0 });
  expect(mockLinkClick).toHaveBeenCalledTimes(1);
});

test("a failed unpin shows an error", async () => {
  mockTogglePin.mockRejectedValueOnce(new Error("PATCH failed"));
  rowNames([first, second]);
  const [unpin] = screen
    .getAllByRole("button")
    .filter((element) => element.tagName === "BUTTON");
  if (!unpin) throw new Error("No unpin button.");
  fireEvent.click(unpin);
  await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1));
  expect(mockTogglePin).toHaveBeenCalledWith(first, false);
});

test("pinning the current agent from the sidebar adds it first when it is off", async () => {
  mockOff.clear();
  mockOff.add(current.id);
  mockSetEnabled.mockClear();
  mockTogglePin.mockReset().mockResolvedValue(undefined);
  mockPinned = [first];
  mockActive = current;
  render(
    <SidebarStateProvider>
      <PinnedAgentsSection sensors={[]} />
    </SidebarStateProvider>
  );

  fireEvent.click(screen.getByRole("link", { name: "Current" }));

  await waitFor(() =>
    expect(mockTogglePin).toHaveBeenCalledWith(current, true)
  );
  expect(mockSetEnabled).toHaveBeenCalledWith(current.id, true);
  expect(mockSetEnabled.mock.invocationCallOrder[0]).toBeLessThan(
    mockTogglePin.mock.invocationCallOrder[0]!
  );
  mockOff.clear();
});
