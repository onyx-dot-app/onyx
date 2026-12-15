import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import { RIGHT_PANEL_BROWSER_TAB } from "@/lib/chat/rightPanel";
import { openAgentBrowser } from "@/lib/chat/browser/agentBrowser";

const browserShown = () =>
  useChatSessionStore
    .getState()
    .sessions.get("s")!
    .rightPanel.tabs.includes(RIGHT_PANEL_BROWSER_TAB);

// The jsdom fetch polyfill has no `Response.json`
const json = (body: object) =>
  new Response(JSON.stringify(body), {
    headers: { "Content-Type": "application/json" },
  });

function serve(response: Response | Error) {
  jest.spyOn(global, "fetch").mockImplementation(async () => {
    if (response instanceof Error) throw response;
    return response;
  });
}

beforeEach(() => {
  window.sessionStorage.clear();
  useChatSessionStore.setState({ sessions: new Map(), currentSessionId: "s" });
  useChatSessionStore.getState().createSession("s");
});

afterEach(() => jest.restoreAllMocks());

test.each([
  {
    name: "a chat without Chrome",
    response: json({ installations: [{}], grant: null, use_chrome: false }),
    shown: true,
  },
  {
    name: "Chrome off for the workspace",
    response: new Response(null, { status: 403 }),
    shown: true,
  },
  {
    name: "a chat with Chrome access",
    response: json({
      installations: [{}],
      grant: { tabs: [] },
      use_chrome: true,
    }),
    shown: false,
  },
  {
    name: "a switch on without a connected Chrome",
    response: json({ installations: [], grant: null, use_chrome: true }),
    shown: false,
  },
  {
    // A sandbox turn runs; the switch binds Chrome at the next turn
    name: "a switch turned on during a sandbox turn",
    response: json({ installations: [{}], grant: null, use_chrome: true }),
    shown: true,
  },
  {
    name: "a failed read",
    response: new Response(null, { status: 503 }),
    shown: false,
  },
  {
    name: "an unreachable server",
    response: new Error("offline"),
    shown: false,
  },
])(
  "$name: the sandbox's Browser tab opens: $shown",
  async ({ response, shown }) => {
    serve(response);
    await openAgentBrowser("s");
    expect(browserShown()).toBe(shown);
  }
);
