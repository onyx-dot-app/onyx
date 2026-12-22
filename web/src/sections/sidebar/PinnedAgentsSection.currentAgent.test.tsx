import { act, fireEvent, render, screen } from "@tests/setup/test-utils";
import { SidebarStateProvider } from "@opal/layouts";
import {
  setAgentChip,
  useActiveAgent,
  useAgentChip,
  useNewChatChipLifetime,
} from "@/lib/agents/hooks";
import type { MinimalAgent } from "@/lib/agents/types";
import { agents as examples } from "@/lib/dev/catalogExamples";
import { useUser } from "@/providers/UserProvider";
import PinnedAgentsSection from "@/sections/sidebar/PinnedAgentsSection";
import { useAppPosition } from "@/lib/navigation/hooks";

const [example] = examples;
if (!example) throw new Error("The local examples have no agent.");
const agent = (id: number, name: string): MinimalAgent => ({
  ...example,
  owner: null,
  owner_group: null,
  id,
  name,
});
const assistant = agent(0, "Assistant");
const alpha = agent(11, "Alpha");
const beta = agent(12, "Beta");
const unpinned = agent(13, "Gamma");
const mockAgents = [assistant, alpha, beta, unpinned];

let mockUrl = new URL("http://onyx.test/app");
const mockUrlListeners = new Set<() => void>();
function mockGo(href: string) {
  mockUrl = new URL(href, mockUrl);
  for (const listener of mockUrlListeners) listener();
}

jest.mock("@opal/navigation", () => {
  const { useSyncExternalStore } =
    jest.requireActual<typeof import("react")>("react");
  const subscribe = (listener: () => void) => {
    mockUrlListeners.add(listener);
    return () => {
      mockUrlListeners.delete(listener);
    };
  };
  const useHref = () => useSyncExternalStore(subscribe, () => mockUrl.href);
  return {
    ...jest.requireActual("@opal/navigation"),
    usePathname: () => new URL(useHref()).pathname,
    useSearchParams: () => new URL(useHref()).searchParams,
    useNavigation: () => ({
      go: mockGo,
      linkTo: (href: string) => ({
        href,
        onClick: (event: { preventDefault: () => void }) => {
          event.preventDefault();
          mockGo(href);
        },
      }),
    }),
  };
});
jest.mock("swr", () => ({
  ...jest.requireActual<typeof import("swr")>("swr"),
  __esModule: true,
  default: (key: string | null) => ({
    data: key === "/api/persona/states" ? [] : mockAgents,
    error: undefined,
    isLoading: false,
    mutate: jest.fn(),
  }),
  useSWRConfig: () => ({ mutate: jest.fn() }),
}));
jest.mock("@/providers/UserProvider", () => ({ useUser: jest.fn() }));
jest.mock("@/lib/agents/svc", () => ({ pinAgents: jest.fn() }));
jest.mock("@/lib/settings/hooks", () => ({ useSettings: () => ({}) }));
jest.mock("@/hooks/useChatSessions", () => () => ({
  currentChatSession: null,
}));

/** The new chat page's parts that show the current agent: the sidebar, the
 * greeting (`AppPage` greets the agent that `useActiveAgent` gives) and the
 * @ pick (the chat title's agent once the chat has messages). New Session is
 * the way back to Onyx on the empty page; Stop Using in the title menu clears
 * the pick in a chat. */
function NewChatPage() {
  const chip = useAgentChip();
  useNewChatChipLifetime(chip.key);
  const current = useActiveAgent();
  const position = useAppPosition();
  return (
    <SidebarStateProvider>
      <PinnedAgentsSection sensors={[]} />
      <p data-testid="greeting">{current?.name}</p>
      <p data-testid="chip">{chip.agent?.name ?? ""}</p>
      <button type="button" onClick={() => setAgentChip(chip.key, beta.id)}>
        @Beta
      </button>
      <button type="button" onClick={() => setAgentChip(chip.key, unpinned.id)}>
        @Gamma
      </button>
      <button type="button" onClick={() => setAgentChip(chip.key, null)}>
        Stop using
      </button>
      <button type="button" onClick={() => position.openNewSession()}>
        New Session
      </button>
    </SidebarStateProvider>
  );
}

function shown() {
  const selected = screen
    .queryAllByRole("link", { current: true })
    .map((link) => link.getAttribute("aria-label") ?? link.textContent);
  return {
    highlighted: selected,
    greeting: screen.getByTestId("greeting").textContent,
    chip: screen.getByTestId("chip").textContent,
  };
}

function clickPinned(target: MinimalAgent) {
  fireEvent.click(screen.getByRole("link", { name: target.name }));
}

function current(target: MinimalAgent) {
  return {
    highlighted: [target.name],
    greeting: target.name,
    chip: target.name,
  };
}

beforeEach(() => {
  jest.mocked(useUser).mockReturnValue({
    user: {
      id: "user-1",
      preferences: { pinned_assistants: [alpha.id, beta.id] },
    },
    userResolution: "resolved",
    refreshUser: jest.fn(),
  } as unknown as ReturnType<typeof useUser>);
  mockUrl = new URL("http://onyx.test/app");
});

afterEach(() => act(() => setAgentChip(null, null)));

test("the sidebar, the greeting and the chip show one current agent", () => {
  render(<NewChatPage />);
  const none = { highlighted: [], greeting: assistant.name, chip: "" };
  expect(shown()).toEqual(none);

  clickPinned(alpha);
  expect(shown()).toEqual(current(alpha));

  fireEvent.click(screen.getByRole("button", { name: "@Beta" }));
  expect(shown()).toEqual(current(beta));

  fireEvent.click(screen.getByRole("button", { name: "New Session" }));
  expect(shown()).toEqual(none);

  clickPinned(alpha);
  expect(shown()).toEqual(current(alpha));
  clickPinned(beta);
  expect(shown()).toEqual(current(beta));
  clickPinned(alpha);
  expect(shown()).toEqual(current(alpha));

  fireEvent.click(screen.getByRole("button", { name: "@Gamma" }));
  expect(shown()).toEqual({
    // The current agent shows as an unpinned row.
    highlighted: [unpinned.name],
    greeting: unpinned.name,
    chip: unpinned.name,
  });
});

test("a link to /app?agentId=N greets N on each visit", () => {
  mockUrl = new URL(`http://onyx.test/app?agentId=${beta.id}`);
  render(<NewChatPage />);
  expect(shown()).toEqual(current(beta));

  fireEvent.click(screen.getByRole("button", { name: "Stop using" }));
  act(() => mockGo("/app"));
  act(() => mockGo(`/app?agentId=${beta.id}`));
  expect(shown()).toEqual(current(beta));
});

test("clicking the pinned agent of the open page drops an @ pick", () => {
  render(<NewChatPage />);
  clickPinned(alpha);
  fireEvent.click(screen.getByRole("button", { name: "@Beta" }));
  expect(shown()).toEqual(current(beta));

  // The same URL as before: the row still drops the pick.
  clickPinned(alpha);
  expect(shown()).toEqual(current(alpha));
});
