import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@tests/setup/test-utils";
import { toast } from "@opal/layouts";
import type { AppSettings } from "@/lib/settings/types";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import {
  clearUnsavedChrome,
  keepUnsavedChrome,
  takeNewChatChrome,
  unsavedChrome,
  useNewChatChrome,
} from "@/lib/chat/browser/chromeChoice";
import { useDropNewChatChromeOnOpen } from "@/lib/chat/browser/hooks";
import ChromeSwitchLineItem, {
  useChromeSwitchAvailable,
} from "@/sections/chat/browser/ChromeSwitchLineItem";

jest.mock("@/lib/settings/hooks", () => {
  const actual = jest.requireActual<typeof import("@/lib/settings/hooks")>(
    "@/lib/settings/hooks"
  );
  return {
    ...actual,
    useSettings: (): AppSettings => ({
      ...actual.useSettings(),
      chrome_browser_available: true,
    }),
  };
});
let mockDefaultBrowser: "SANDBOX" | "CHROME" = "SANDBOX";
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({
    user: { preferences: { default_browser: mockDefaultBrowser } },
  }),
}));
jest.mock("@/providers/IncognitoProvider", () => ({
  useIncognito: () => ({ incognitoEnabled: false }),
}));
let mockSearchParams = new URLSearchParams();
jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => "/app",
  useSearchParams: () => mockSearchParams,
}));
// The run lookup of the chat: undefined while it loads, null for a chat
// that is not a run's.
let mockRun: { task_id: string } | null | undefined = null;
jest.mock("@/lib/scheduledTasks/hooks", () => ({
  ...jest.requireActual<typeof import("@/lib/scheduledTasks/hooks")>(
    "@/lib/scheduledTasks/hooks"
  ),
  useScheduledRunOfChat: () => ({
    data: mockRun,
    isLoading: mockRun === undefined,
  }),
}));

const GRANT = { tabs: [], current: null, expires_at: 0 };
let state: {
  installations: unknown[];
  grant: typeof GRANT | null;
  use_chrome: boolean | null;
};
let puts: { url: string; body: unknown }[];
let failPut: boolean;
let installationsServed: boolean;

beforeEach(() => {
  mockDefaultBrowser = "SANDBOX";
  mockRun = null;
  mockSearchParams = new URLSearchParams();
  state = { installations: [{}], grant: null, use_chrome: null };
  puts = [];
  failPut = false;
  installationsServed = false;
  useNewChatChrome.setState({ on: undefined });
  global.fetch = jest.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === "PUT") {
      const body = JSON.parse(String(init.body)) as { use_chrome: boolean };
      puts.push({ url: String(url), body });
      if (failPut) return new Response(null, { status: 500 });
      state = {
        ...state,
        use_chrome: body.use_chrome,
        grant: body.use_chrome ? state.grant : null,
      };
      return new Response(null, { status: 200 });
    }
    const forInstallations = String(url).endsWith("/installations");
    installationsServed ||= forInstallations;
    const body = forInstallations ? state.installations : state;
    return new Response(JSON.stringify(body), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  });
});

/** Lets the installations read land, so no update runs after the test. */
async function installationsLoaded() {
  await waitFor(() => expect(installationsServed).toBe(true));
  await act(async () => {});
}

function renderFor(sessionId: string | null) {
  useChatSessionStore.setState({ currentSessionId: sessionId });
  render(<ChromeSwitchLineItem />);
  return screen.getByRole("switch", { name: "Use your Chrome in this chat" });
}

test("a new chat starts from the user's default browser, and its first message takes the choice", async () => {
  mockDefaultBrowser = "CHROME";
  const toggle = renderFor(null);
  await installationsLoaded();
  expect(toggle).toBeChecked();

  fireEvent.click(toggle);
  expect(toggle).not.toBeChecked();
  const taken: (string | null)[] = [];
  act(() => {
    taken.push(takeNewChatChrome(), takeNewChatChrome());
  });
  // The first message used the choice up
  expect(taken).toEqual(["sandbox", null]);
});

function DropOnOpen() {
  useDropNewChatChromeOnOpen();
  return null;
}

test("opening a chat drops a new chat's choice", async () => {
  render(<DropOnOpen />);
  const toggle = renderFor(null);
  await installationsLoaded();
  fireEvent.click(toggle);
  expect(toggle).toBeChecked();
  act(() => {
    useChatSessionStore.setState({ currentSessionId: "chat-0" });
  });
  act(() => {
    useChatSessionStore.setState({ currentSessionId: null });
  });
  expect(useNewChatChrome.getState().on).toBeUndefined();
  expect(
    screen.getByRole("switch", { name: "Use your Chrome in this chat" })
  ).not.toBeChecked();
});

test("a chat's switch is the server's, and turning it off saves off even without a cached grant", async () => {
  state = { installations: [{}], grant: null, use_chrome: true };
  const toggle = renderFor("chat-1");
  await waitFor(() => expect(toggle).toBeChecked());

  fireEvent.click(toggle);
  await waitFor(() =>
    expect(puts).toEqual([
      {
        url: "/api/chat/sessions/chat-1/browser/chrome",
        body: { use_chrome: false },
      },
    ])
  );
  await waitFor(() => expect(toggle).not.toBeChecked());
});

test("a saved switch replaces the chat's kept choice, so a retry does not undo it", async () => {
  state = { installations: [{}], grant: null, use_chrome: true };
  keepUnsavedChrome("chat-kept", "chrome");
  const toggle = renderFor("chat-kept");
  await waitFor(() => expect(toggle).toBeChecked());
  fireEvent.click(toggle);
  await waitFor(() => expect(puts).toHaveLength(1));
  await waitFor(() => expect(unsavedChrome("chat-kept")).toBeNull());
  await installationsLoaded();
});

test("a chat's kept choice shows in its switch until it is cleared", async () => {
  state = { installations: [{}], grant: null, use_chrome: false };
  keepUnsavedChrome("chat-shown", "chrome");
  const toggle = renderFor("chat-shown");
  await waitFor(() => expect(toggle).toBeChecked());
  act(() => clearUnsavedChrome("chat-shown"));
  await waitFor(() => expect(toggle).not.toBeChecked());
  await installationsLoaded();
});

test("a failed change shows the server's switch again", async () => {
  state = { installations: [{}], grant: GRANT, use_chrome: true };
  failPut = true;
  const error = jest.spyOn(toast, "error");
  const toggle = renderFor("chat-2");
  await waitFor(() => expect(toggle).toBeChecked());

  fireEvent.click(toggle);
  await waitFor(() => expect(puts).toHaveLength(1));
  await waitFor(() => expect(toggle).toBeChecked());
  expect(error).toHaveBeenCalledWith(
    "Could not change Your Chrome. Try again."
  );
});

test("without a connected Chrome, the row links to the extension instead of the switch", async () => {
  state = { installations: [], grant: null, use_chrome: false };
  useChatSessionStore.setState({ currentSessionId: "chat-3" });
  render(<ChromeSwitchLineItem />);
  expect(await screen.findByText("Not connected")).toBeVisible();
  expect(
    screen.getByRole("link", { name: "Get the Chrome extension" })
  ).toHaveAttribute(
    "href",
    "https://chromewebstore.google.com/detail/onyx/dacfbnglakogghooelgjflkhjcdbemia"
  );
  expect(
    screen.queryByRole("switch", { name: "Use your Chrome in this chat" })
  ).toBeNull();
});

test("without a connected Chrome, a switch that is on can still turn off", async () => {
  state = { installations: [], grant: null, use_chrome: true };
  const toggle = renderFor("chat-4");
  await waitFor(() => expect(toggle).toBeEnabled());
  expect(toggle).toBeChecked();
  fireEvent.click(toggle);
  await waitFor(() => expect(puts[0]?.body).toEqual({ use_chrome: false }));
  // Off, the link takes the switch's place
  expect(
    await screen.findByRole("link", { name: "Get the Chrome extension" })
  ).toBeVisible();
});

function SwitchAvailable() {
  return <p>{useChromeSwitchAvailable() ? "available" : "hidden"}</p>;
}

it("hides the switch in an automation run's chat", () => {
  const { rerender } = render(<SwitchAvailable />);
  expect(screen.getByText("available")).toBeInTheDocument();
  mockRun = { task_id: "task" };
  rerender(<SwitchAvailable />);
  expect(screen.getByText("hidden")).toBeInTheDocument();
});

it("keeps the switch hidden while the chat's run lookup loads", () => {
  mockSearchParams = new URLSearchParams("chatId=chat-1");
  mockRun = undefined;
  const { rerender } = render(<SwitchAvailable />);
  expect(screen.getByText("hidden")).toBeInTheDocument();
  mockRun = null;
  rerender(<SwitchAvailable />);
  expect(screen.getByText("available")).toBeInTheDocument();
});
