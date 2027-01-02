import { act, fireEvent, render, screen } from "@tests/setup/test-utils";
import { SidebarStateProvider } from "@opal/layouts";
import {
  stopAgentChip,
  useActiveAgent,
  useAgentChip,
  useNewChatChipLifetime,
  useSidebarHighlight,
} from "@/lib/agents/hooks";
import type { MinimalAgent } from "@/lib/agents/types";
import { useUser } from "@/providers/UserProvider";
import PinnedAgentsSection from "@/sections/sidebar/PinnedAgentsSection";
import { useAppPosition } from "@/lib/navigation/hooks";
import { makeAgent } from "@tests/setup/agentTestUtils";

const agent = (id: number, name: string) => makeAgent({ id, name });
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
let mockSettings: { disable_default_assistant?: boolean } = {};
jest.mock("@/lib/settings/hooks", () => ({ useSettings: () => mockSettings }));
jest.mock("@/hooks/useChatSessions", () => () => ({
  currentChatSession: null,
}));

/** The new chat page's parts that show the current agent: the sidebar, the
 * greeting (`AppPage` greets the agent that `useActiveAgent` gives) and the
 * chip of the agent that the chat starts with. `@` names a subagent and
 * changes none of them. New Session is the way back to Onyx on the empty
 * page; Stop using stops the chosen agent. */
function NewChatPage() {
  const chip = useAgentChip();
  useNewChatChipLifetime(chip.key);
  const current = useActiveAgent();
  const position = useAppPosition();
  const highlight = useSidebarHighlight();
  return (
    <SidebarStateProvider>
      <PinnedAgentsSection sensors={[]} />
      <p data-testid="new-session">{highlight.newSession ? "selected" : ""}</p>
      <p data-testid="greeting">{current?.name}</p>
      <p data-testid="chip">{chip.agent?.name ?? ""}</p>
      <button type="button" onClick={() => stopAgentChip(chip.key)}>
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
    newSession: screen.getByTestId("new-session").textContent === "selected",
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
    newSession: false,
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
  mockSettings = {};
});

afterEach(() => act(() => stopAgentChip(null)));

test("a shared chat highlights no pinned agent, also with Default Chat off", () => {
  // The viewer's fallback is the first pin, not the shared chat's agent.
  mockSettings = { disable_default_assistant: true };
  mockUrl = new URL("http://onyx.test/app?sharedChatId=chat-1");
  render(<NewChatPage />);
  expect(shown().highlighted).toEqual([]);
});

test("the sidebar, the greeting and the chip show one current agent", () => {
  render(<NewChatPage />);
  const none = {
    highlighted: [],
    newSession: true,
    greeting: assistant.name,
    chip: "",
  };
  expect(shown()).toEqual(none);

  clickPinned(alpha);
  expect(shown()).toEqual(current(alpha));

  fireEvent.click(screen.getByRole("button", { name: "New Session" }));
  expect(shown()).toEqual(none);

  clickPinned(alpha);
  expect(shown()).toEqual(current(alpha));
  clickPinned(beta);
  expect(shown()).toEqual(current(beta));
  clickPinned(alpha);
  expect(shown()).toEqual(current(alpha));

  act(() => mockGo(`/app?agentId=${unpinned.id}`));
  expect(shown()).toEqual({
    // An agent that is not pinned has no row: New Session stands for the
    // new chat, and the greeting names the agent.
    highlighted: [],
    newSession: true,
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

test("clicking the pinned agent of the open page drops its stop", () => {
  render(<NewChatPage />);
  clickPinned(alpha);
  fireEvent.click(screen.getByRole("button", { name: "Stop using" }));
  expect(shown().chip).toBe("");

  // The same URL as before: the row still drops the stop.
  clickPinned(alpha);
  expect(shown()).toEqual(current(alpha));
});
