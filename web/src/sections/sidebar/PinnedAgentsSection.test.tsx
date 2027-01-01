import { KeyboardSensor, useSensor, useSensors } from "@dnd-kit/core";
import { sortableKeyboardCoordinates } from "@dnd-kit/sortable";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import { SidebarStateProvider, toast } from "@opal/layouts";
import type { MinimalAgent } from "@/lib/agents/types";
import PinnedAgentsSection from "@/sections/sidebar/PinnedAgentsSection";
import { makeAgent } from "@tests/setup/agentTestUtils";

const agent = (id: number, name: string) => makeAgent({ id, name });
const [assistant, first, second] = [
  agent(0, "Assistant"),
  agent(11, "First"),
  agent(12, "Second"),
];

let mockPinned: MinimalAgent[] = [];
let mockHighlighted: number | null = null;
let mockActive: MinimalAgent | undefined;
const mockUpdatePins = jest.fn();
const mockTogglePin = jest.fn();
const mockLinkClick = jest.fn();

jest.mock("@opal/layouts", () => ({
  ...jest.requireActual("@opal/layouts"),
  toast: { error: jest.fn() },
}));

jest.mock("@/lib/agents/hooks", () => ({
  resetNewChatChip: jest.fn(),
  useActiveAgent: () => mockActive,
  useSidebarHighlight: () => ({
    pinnedAgentId: mockHighlighted,
    newSession: mockHighlighted === null,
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

function rowNames(pinned: MinimalAgent[], highlighted: number | null = null) {
  mockPinned = pinned;
  mockHighlighted = highlighted;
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
  ["hides the Assistant", [assistant, first, second], ["First", "Second"]],
  // The chat's title names an agent in use that is not pinned.
  ["shows only pins, in their order", [second, first], ["Second", "First"]],
  ["shows nothing with no pins", [], []],
])("%s", (_, pinned, names) => {
  expect(rowNames(pinned)).toEqual(
    names.map((name) => expect.stringContaining(name))
  );
  expect(screen.queryByTestId("AppSidebar/pinned-agents") !== null).toBe(
    names.length > 0
  );
});

const many = Array.from({ length: 8 }, (_, index) =>
  agent(20 + index, `Agent ${index + 1}`)
);
const shownNames = () =>
  screen.getAllByTestId("PinnedAgentRow").map((row) => row.textContent);

test("many pins show the first five until Show more", () => {
  expect(rowNames(many)).toHaveLength(5);
  fireEvent.click(screen.getByRole("button", { name: "Show more" }));
  expect(shownNames()).toHaveLength(8);
  fireEvent.click(screen.getByRole("button", { name: "Show less" }));
  expect(shownNames()).toHaveLength(5);
});

test("the agent in use keeps its row in the collapsed list", () => {
  // In a saved chat no pinned row is highlighted.
  mockActive = many[7];
  const names = rowNames(many, null);
  mockActive = undefined;
  expect(names).toHaveLength(6);
  expect(names[5]).toContain("Agent 8");
});

test.each([
  ["six pins", 6, undefined],
  ["seven pins with the seventh in use", 7, many[6]],
])("%s all show, as Show more would hide only one", (_, count, active) => {
  mockActive = active;
  const names = rowNames(many.slice(0, count));
  mockActive = undefined;
  expect(names).toHaveLength(count);
  expect(
    screen.queryByRole("button", { name: "Show more" })
  ).not.toBeInTheDocument();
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

test.each(["Enter", "Space"])(
  "%s on a row's link or unpin button reaches it and starts no drag",
  (code) => {
    mockPinned = [first, second];
    render(
      <SidebarStateProvider>
        <KeyboardSection />
      </SidebarStateProvider>
    );
    const [row] = screen.getAllByTestId("PinnedAgentRow");
    if (!row) throw new Error("No row.");
    const key = code === "Space" ? " " : code;
    for (const control of [
      within(row).getByRole("link", { name: /First/ }),
      within(row).getByRole("button"),
    ]) {
      act(() => control.focus());
      // fireEvent returns false when a handler prevented the default action.
      expect(fireEvent.keyDown(control, { code, key })).toBe(true);
      expect(row.getAttribute("aria-pressed")).not.toBe("true");
    }
  }
);

test("Space on the row itself starts a keyboard reorder", () => {
  mockPinned = [first, second];
  render(
    <SidebarStateProvider>
      <KeyboardSection />
    </SidebarStateProvider>
  );
  const [row] = screen.getAllByTestId("PinnedAgentRow");
  if (!row) throw new Error("No row.");
  act(() => row.focus());
  expect(fireEvent.keyDown(row, { code: "Space", key: " " })).toBe(false);
  fireEvent.keyDown(row, { code: "Escape", key: "Escape" });
});

// Moves the row at `from` one place down with the keyboard.
async function moveDown(from: number) {
  jest.useFakeTimers();
  // jsdom has no layout: each row gets a place by its order.
  const rects = jest
    .spyOn(HTMLElement.prototype, "getBoundingClientRect")
    .mockImplementation(function (this: HTMLElement) {
      const index = screen.getAllByTestId("PinnedAgentRow").indexOf(this);
      return new DOMRect(0, Math.max(index, 0) * 36, 200, 36);
    });
  const section = (
    <SidebarStateProvider>
      <KeyboardSection />
    </SidebarStateProvider>
  );
  const { rerender } = render(section);
  const row = screen.getAllByTestId("PinnedAgentRow")[from];
  if (!row) throw new Error("No row.");
  act(() => row.focus());
  for (const code of ["Space", "ArrowDown", "Space"]) {
    fireEvent.keyDown(row, { code });
    // The keyboard sensor listens from the next task on.
    await act(() => jest.advanceTimersByTimeAsync(1));
  }
  // The mocked pins do not redraw the list.
  rerender(
    <SidebarStateProvider>
      <KeyboardSection />
    </SidebarStateProvider>
  );
  rects.mockRestore();
  jest.useRealTimers();
}

test("no agent moves onto the extra row, where it would hide", async () => {
  mockUpdatePins.mockResolvedValue(undefined);
  mockPinned = many;
  mockActive = many[7];
  await moveDown(4);
  expect(mockUpdatePins).not.toHaveBeenCalled();
  cleanup();
  await moveDown(3);
  mockActive = undefined;
  expect(mockUpdatePins).toHaveBeenCalledTimes(1);
});

test("a drop in a full list does not collapse it", async () => {
  const seven = many.slice(0, 7);
  mockPinned = seven;
  mockActive = many[5];
  mockUpdatePins.mockImplementation((pins: MinimalAgent[]) => {
    mockPinned = pins;
    return Promise.resolve();
  });
  await moveDown(4);
  mockActive = undefined;
  expect(mockUpdatePins).toHaveBeenCalledTimes(1);
  expect(shownNames()).toHaveLength(7);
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
