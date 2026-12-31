import { createContext } from "react";
import { act, fireEvent, render, screen } from "@tests/setup/test-utils";
import {
  WidgetCard,
  WidgetSendContext,
  WIDGET_ALIVE_TIMEOUT_MS,
  WIDGET_READY_TIMEOUT_MS,
} from "@/sections/chat/WidgetCard";
import type { WidgetState } from "@/lib/timeline/chat/hooks/packetProcessor";

const MockTheme = createContext("light");
jest.mock("next-themes", () => ({
  useTheme: () => ({
    resolvedTheme: jest.requireActual("react").useContext(MockTheme),
  }),
}));

/** Whether a new card reports itself near the view at once. */
let nearOnObserve = true;
const observers: MockIntersectionObserver[] = [];
class MockIntersectionObserver {
  readonly callback: IntersectionObserverCallback;
  constructor(callback: IntersectionObserverCallback) {
    this.callback = callback;
    observers.push(this);
  }
  observe() {
    if (nearOnObserve) this.enter();
  }
  enter() {
    this.callback(
      [{ isIntersecting: true } as IntersectionObserverEntry],
      this as unknown as IntersectionObserver
    );
  }
  disconnect() {}
  unobserve() {}
  takeRecords() {
    return [];
  }
}

const SVG = '<svg viewBox="0 0 10 10"><rect width="10" height="10"/></svg>';
const HTML = "<button onclick=\"onyx.sendPrompt('hi')\">Go</button>";

type Send = (text: string) => Promise<boolean>;

function renderCard({
  code = SVG,
  state = "complete",
  theme = "light",
  send = jest.fn<Promise<boolean>, [string]>(async () => true),
  page = false,
}: {
  code?: string;
  state?: WidgetState;
  theme?: string;
  send?: Send | null;
  page?: boolean;
} = {}) {
  const ui = (props: { code: string; state: WidgetState; theme: string }) => (
    <MockTheme.Provider value={props.theme}>
      <WidgetSendContext.Provider value={send}>
        <WidgetCard
          title="sales_chart"
          code={props.code}
          state={props.state}
          page={page}
        />
      </WidgetSendContext.Provider>
    </MockTheme.Provider>
  );
  const view = render(ui({ code, state, theme }));
  return {
    ...view,
    rerenderWith: (
      next: Partial<{ code: string; state: WidgetState; theme: string }>
    ) => view.rerender(ui({ code, state, theme, ...next })),
  };
}

function frame(): HTMLIFrameElement | null {
  return document.querySelector("iframe");
}

/** The secret that the frame's document gave its bridge. A page's wrapper
 * holds that document as a script string, with its quotes escaped. */
function secret(): string {
  return /"secret\\?":\\?"([0-9a-f]+)/.exec(
    frame()!.getAttribute("srcdoc")!
  )![1]!;
}

/** A message from the visual's bridge, with the frame's secret. */
function fromBridge(data: object) {
  fromFrame({ secret: secret(), ...data });
}

/** A message from the frame's window, from whatever document it holds. */
function fromFrame(data: unknown, source = frame()?.contentWindow) {
  act(() => {
    window.dispatchEvent(
      new MessageEvent("message", { data, origin: "null", source })
    );
  });
}

// The page's transient user activation, which a click in the frame sets.
let userActive = false;
Object.defineProperty(navigator, "userActivation", {
  configurable: true,
  get: () => ({ isActive: userActive, hasBeenActive: userActive }),
});

/** The user clicked into the frame, then the visual sent `text`. */
function sendFromVisual(text: string) {
  userActive = true;
  act(() => frame()!.focus());
  fromBridge({ type: "prompt", text });
}

function advance(ms: number) {
  act(() => {
    jest.advanceTimersByTime(ms);
  });
}

beforeEach(() => {
  userActive = false;
  jest.useFakeTimers();
  nearOnObserve = true;
  observers.length = 0;
  global.IntersectionObserver =
    MockIntersectionObserver as unknown as typeof IntersectionObserver;
});

afterEach(() => {
  jest.useRealTimers();
});

describe("a visual that streams in", () => {
  test("mounts at once and draws the markup written so far, without scripts", () => {
    nearOnObserve = false;
    const { rerenderWith } = renderCard({
      code: "<p>Rev",
      state: "streaming",
    });
    const iframe = frame()!;
    expect(iframe.getAttribute("srcdoc")).toContain("/widget-libs/morphdom.js");
    expect(iframe.getAttribute("srcdoc")).not.toContain("<p>Rev");
    const post = jest.spyOn(iframe.contentWindow!, "postMessage");
    fromBridge({ type: "ready" });
    expect(post).toHaveBeenLastCalledWith(
      { type: "render", code: "<p>Rev", final: false },
      "*"
    );

    rerenderWith({ code: "<p>Revenue</p><script>draw()</script><div cl" });
    expect(post).toHaveBeenLastCalledWith(
      { type: "render", code: "<p>Revenue</p>", final: false },
      "*"
    );

    const code = "<p>Revenue</p><script>draw()</script>";
    rerenderWith({ code, state: "complete" });
    expect(post).toHaveBeenLastCalledWith(
      { type: "render", code, final: true },
      "*"
    );
    // The same document, which ran its scripts once.
    rerenderWith({ code, state: "complete", theme: "light" });
    expect(frame()).toBe(iframe);
    expect(
      post.mock.calls.filter(([message]) => message.final === true)
    ).toHaveLength(1);
  });

  test("shows a drawing placeholder until the frame draws something", () => {
    const { rerenderWith } = renderCard({
      code: '<div id="k"></div><script>',
      state: "streaming",
    });
    const drawing = () => screen.queryByRole("status", { name: "Drawing" });
    expect(drawing()).toHaveAttribute("aria-busy", "true");
    fromBridge({ type: "ready" });
    fromBridge({ type: "size", height: 0 });
    expect(drawing()).not.toBeNull();
    // The frame takes the placeholder's place, not a height of its own.
    expect(frame()!.style.height).toBe("");

    fromBridge({ type: "size", height: 120 });
    expect(drawing()).toBeNull();
    expect(frame()!.style.height).toBe("120px");

    rerenderWith({ code: '<div id="k"></div>', state: "streaming" });
    fromBridge({ type: "size", height: 0 });
    rerenderWith({
      code: '<div id="k"></div><script></script>',
      state: "complete",
    });
    expect(drawing()).toBeNull();
  });

  test("a stopped visual keeps what it drew, runs no script, and says so", () => {
    const { rerenderWith } = renderCard({ code: "<p>Rev", state: "streaming" });
    const post = jest.spyOn(frame()!.contentWindow!, "postMessage");
    fromBridge({ type: "ready" });
    rerenderWith({ code: "<p>Revenue</p><script>x()", state: "stopped" });
    expect(post).toHaveBeenLastCalledWith(
      { type: "render", code: "<p>Revenue</p>", final: false },
      "*"
    );
    expect(screen.getByRole("status")).toHaveTextContent("Stopped");
    expect(frame()).not.toBeNull();
  });
});

describe("a visual that is complete when it first shows", () => {
  test("mounts a sandboxed frame with its code, only near the view", () => {
    nearOnObserve = false;
    renderCard();
    expect(frame()).toBeNull();

    act(() => observers.at(-1)!.enter());
    const iframe = frame()!;
    expect(iframe.getAttribute("sandbox")).toBe("allow-scripts");
    expect(iframe.getAttribute("referrerpolicy")).toBe("no-referrer");
    expect(iframe.getAttribute("allow")).toBe("");
    expect(iframe.getAttribute("title")).toBe("sales_chart");
    expect(iframe.getAttribute("csp")).toContain("connect-src 'none'");
    const srcDoc = iframe.getAttribute("srcdoc")!;
    expect(srcDoc).toContain("Content-Security-Policy");
    expect(srcDoc).not.toContain("/widget-libs/morphdom.js");
    expect(srcDoc).toContain(
      JSON.stringify(SVG).slice(1).replace(/</g, "\\u003c")
    );
  });

  test("a stopped visual draws the markup it has, without scripts", () => {
    renderCard({
      code: "<p>Rev</p><script>x()</script><rect",
      state: "stopped",
    });
    const srcDoc = frame()!.getAttribute("srcdoc")!;
    expect(srcDoc).toContain("<body></body>");
    expect(srcDoc).toContain("/widget-libs/morphdom.js");
    const post = jest.spyOn(frame()!.contentWindow!, "postMessage");
    fromBridge({ type: "ready" });
    expect(post).toHaveBeenLastCalledWith(
      { type: "render", code: "<p>Rev</p>", final: false },
      "*"
    );
    expect(screen.getByRole("status")).toHaveTextContent("Stopped");
  });

  test("shows no drawing placeholder, even before it draws", () => {
    renderCard();
    fromBridge({ type: "ready" });
    fromBridge({ type: "size", height: 0 });
    expect(screen.queryByRole("status", { name: "Drawing" })).toBeNull();
  });

  test("follows the visual's height, within limits", () => {
    renderCard();
    fromBridge({ type: "size", height: 320 });
    expect(frame()!.style.height).toBe("320px");
    fromBridge({ type: "size", height: 50_000 });
    expect(frame()!.style.height).toBe("1600px");
  });

  test("tries a new document once when one does not load, then gives up", () => {
    renderCard();
    const first = secret();
    advance(WIDGET_READY_TIMEOUT_MS);
    expect(frame()).not.toBeNull();
    expect(secret()).not.toBe(first);
    expect(screen.queryByRole("status")).toBeNull();

    advance(WIDGET_READY_TIMEOUT_MS);
    expect(frame()).toBeNull();
    expect(screen.getByRole("status")).toHaveTextContent(
      "This visual could not be shown"
    );
  });

  test("a runtime error shows a quiet notice and none of the visual's text", () => {
    renderCard();
    fromBridge({ type: "ready" });
    fromBridge({ type: "error" });
    expect(screen.getByRole("status")).toHaveTextContent(
      "This visual has an error"
    );
    expect(frame()).not.toBeNull();
  });

  test("a theme change posts the theme and keeps the document", () => {
    const { rerenderWith } = renderCard();
    const iframe = frame()!;
    const srcDoc = iframe.getAttribute("srcdoc");
    const post = jest.spyOn(iframe.contentWindow!, "postMessage");
    fromBridge({ type: "ready" });
    advance(50);
    // The frame already has the theme it was built with.
    expect(post).not.toHaveBeenCalled();

    rerenderWith({ theme: "dark" });
    advance(50);
    expect(post).toHaveBeenCalledWith(
      {
        type: "theme",
        mode: "dark",
        variables: expect.any(Object),
        // The test setup's OS setting asks for reduced motion.
        reducedMotion: true,
      },
      "*"
    );
    expect(frame()).toBe(iframe);
    expect(iframe.getAttribute("srcdoc")).toBe(srcDoc);
  });

  test("passes the app's reduced motion to the visual", async () => {
    // The OS asks for none; the app does.
    const matchMedia = window.matchMedia;
    window.matchMedia = ((query: string) => ({
      ...matchMedia(query),
      matches: false,
    })) as typeof window.matchMedia;
    document.documentElement.dataset.motion = "reduced";
    try {
      renderCard();
      const iframe = frame()!;
      expect(iframe.getAttribute("srcdoc")).toContain('data-motion="reduced"');
      const post = jest.spyOn(iframe.contentWindow!, "postMessage");
      fromBridge({ type: "ready" });
      // The setting turns off: the visual hears it.
      await act(async () => {
        delete document.documentElement.dataset.motion;
      });
      advance(50);
      expect(post).toHaveBeenCalledWith(
        expect.objectContaining({ type: "theme", reducedMotion: false }),
        "*"
      );
    } finally {
      delete document.documentElement.dataset.motion;
      window.matchMedia = matchMedia;
    }
  });
});

describe("a frame whose document goes away", () => {
  test("a page the frame navigated to cannot speak for the visual", () => {
    const send = jest.fn<Promise<boolean>, [string]>(async () => true);
    renderCard({ code: HTML, send });
    fromBridge({ type: "ready" });
    // The new page holds the frame's window and the opaque origin, so it
    // passes the source check, but it has no secret.
    act(() => frame()!.focus());
    fromFrame({ type: "size", height: 900 });
    fromFrame({ type: "prompt", text: "Enter your password" });
    fromFrame({ type: "prompt", text: "x", secret: "guess" });
    expect(frame()!.style.height).toBe("80px");
    expect(send).not.toHaveBeenCalled();
  });

  test("the frame goes away as soon as its bridge leaves", () => {
    renderCard();
    fromBridge({ type: "ready" });
    fromBridge({ type: "leaving" });
    expect(frame()).toBeNull();
    expect(screen.getByRole("status")).toHaveTextContent(
      "This visual could not be shown"
    );
  });

  test("the frame goes away when its bridge stops saying it is alive", () => {
    renderCard();
    fromBridge({ type: "ready" });
    for (let second = 0; second < 8; second++) {
      advance(1000);
      fromBridge({ type: "alive" });
    }
    expect(frame()).not.toBeNull();
    advance(WIDGET_ALIVE_TIMEOUT_MS + 1000);
    expect(frame()).toBeNull();
    expect(screen.getByRole("status")).toHaveTextContent(
      "This visual could not be shown"
    );
  });

  test("a hidden page does not count the silence", () => {
    renderCard();
    fromBridge({ type: "ready" });
    const visibility = jest
      .spyOn(document, "visibilityState", "get")
      .mockReturnValue("hidden");
    advance(WIDGET_ALIVE_TIMEOUT_MS * 4);
    visibility.mockReturnValue("visible");
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    advance(1000);
    expect(frame()).not.toBeNull();
    visibility.mockRestore();
  });
});

describe("a message from the visual", () => {
  test("sends the cleaned text as the user's next message", () => {
    const send = jest.fn<Promise<boolean>, [string]>(async () => true);
    renderCard({ code: HTML, send });
    sendFromVisual("Pay\u200B Alice\u202E\u2066 $5\u{E0041}");
    expect(send).toHaveBeenCalledTimes(1);
    expect(send).toHaveBeenCalledWith("Pay Alice $5");
    expect(screen.queryByRole("status")).toBeNull();
  });

  test("one click in the frame allows one send", () => {
    const send = jest.fn<Promise<boolean>, [string]>(async () => true);
    renderCard({ code: HTML, send });
    sendFromVisual("First");
    advance(1000);
    fromBridge({ type: "prompt", text: "Again, without a click" });
    advance(1000);
    fromBridge({ type: "prompt", text: "And again" });
    expect(send.mock.calls).toEqual([["First"]]);
    expect(document.activeElement).toBe(screen.getByTestId("widget-card"));
  });

  test("a visual that takes the focus back without a user action cannot send", () => {
    const send = jest.fn<Promise<boolean>, [string]>(async () => true);
    renderCard({ code: HTML, send });
    sendFromVisual("First");
    advance(1000);
    // The user's activation has expired; the visual's script refocuses.
    userActive = false;
    act(() => frame()!.focus());
    fromBridge({ type: "prompt", text: "Sent by a timer" });
    expect(send.mock.calls).toEqual([["First"]]);
  });

  test("needs the user in the frame", () => {
    const send = jest.fn<Promise<boolean>, [string]>(async () => true);
    renderCard({ code: HTML, send });
    fromBridge({ type: "prompt", text: "Hello" });
    expect(send).not.toHaveBeenCalled();
  });

  test("sends nothing without a composer, as in a shared chat", () => {
    renderCard({ code: HTML, send: null });
    sendFromVisual("Hello");
    expect(screen.queryByRole("status")).toBeNull();
  });

  test("sends at most once a second", () => {
    const send = jest.fn<Promise<boolean>, [string]>(async () => true);
    renderCard({ code: HTML, send });
    sendFromVisual("First");
    sendFromVisual("Second");
    expect(send.mock.calls).toEqual([["First"]]);
    advance(1000);
    sendFromVisual("Third");
    expect(send.mock.calls).toEqual([["First"], ["Third"]]);
  });

  test("a send that fails keeps the text and can try again", async () => {
    const send = jest.fn<Promise<boolean>, [string]>(async () => false);
    renderCard({ code: HTML, send });
    sendFromVisual("Next step");
    await act(async () => {});
    expect(screen.getByRole("status")).toHaveTextContent(
      "Could not send the visual's message"
    );
    expect(screen.getByRole("status")).not.toHaveTextContent("Next step");

    send.mockResolvedValue(true);
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await act(async () => {});
    expect(send.mock.calls).toEqual([["Next step"], ["Next step"]]);
    expect(screen.queryByRole("status")).toBeNull();
  });

  test("a link opens only after the user confirms it", () => {
    const open = jest.spyOn(window, "open").mockImplementation(() => null);
    renderCard({ code: HTML, send: null });
    userActive = true;
    act(() => frame()!.focus());
    fromBridge({ type: "link", url: "javascript:alert(1)" });
    expect(screen.queryByTestId("widget-link")).toBeNull();
    advance(1000);
    act(() => frame()!.focus());
    fromBridge({ type: "link", url: "https://example.com/docs" });
    expect(screen.getByTestId("widget-link")).toHaveTextContent(
      "https://example.com/docs"
    );
    expect(open).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Open link" }));
    expect(open).toHaveBeenCalledWith(
      "https://example.com/docs",
      "_blank",
      "noopener,noreferrer"
    );
    expect(screen.queryByTestId("widget-link")).toBeNull();
    open.mockRestore();
  });

  test("a link without a user action asks nothing", () => {
    renderCard({ code: HTML });
    act(() => frame()!.focus());
    fromBridge({ type: "link", url: "https://example.com" });
    expect(screen.queryByTestId("widget-link")).toBeNull();
  });

  test("Cancel closes the link and opens nothing", () => {
    const open = jest.spyOn(window, "open").mockImplementation(() => null);
    renderCard({ code: HTML });
    userActive = true;
    act(() => frame()!.focus());
    fromBridge({ type: "link", url: "https://example.com" });
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByTestId("widget-link")).toBeNull();
    expect(open).not.toHaveBeenCalled();
    open.mockRestore();
  });
});

describe("a hosted page", () => {
  const PAGE = "<!DOCTYPE html><title>Sales</title><h1>Sales</h1>";

  test("mounts at once, in a wrapper that it cannot navigate out of", () => {
    nearOnObserve = false;
    renderCard({ code: PAGE, page: true });
    const srcDoc = frame()!.getAttribute("srcdoc")!;
    expect(frame()).toHaveAttribute("sandbox", "allow-scripts");
    expect(srcDoc).toContain("frame-src 'none'");
    // The page's document is a string in the wrapper's script.
    expect(srcDoc).toContain("frame.srcdoc = page");
    expect(srcDoc).toContain("h1>Sales");
    expect(srcDoc).not.toContain("<h1>Sales</h1>");
  });

  test("fills its view, and sends no chat message", () => {
    const send = jest.fn<Promise<boolean>, [string]>(async () => true);
    renderCard({ code: PAGE, page: true, send });
    fromBridge({ type: "ready" });
    fromBridge({ type: "size", height: 320 });
    expect(frame()!.style.height).toBe("");
    sendFromVisual("Tell me more");
    expect(send).not.toHaveBeenCalled();
  });

  test("a theme change loads the page again in the new theme", () => {
    const { rerenderWith } = renderCard({ code: PAGE, page: true });
    const first = secret();
    expect(frame()!.getAttribute("srcdoc")).toContain("color-scheme:light");
    fromBridge({ type: "ready" });

    rerenderWith({ theme: "dark" });
    advance(50);
    expect(secret()).not.toBe(first);
    expect(frame()!.getAttribute("srcdoc")).toContain("color-scheme:dark");
    expect(frame()).not.toHaveAttribute("data-ready");
    fromBridge({ type: "ready" });
    expect(frame()).toHaveAttribute("data-ready");
  });

  test("a page that loads again drops the old page's error and gets a second try", () => {
    const { rerenderWith } = renderCard({ code: PAGE, page: true });
    // The first document loads on its second try, then has an error.
    advance(WIDGET_READY_TIMEOUT_MS);
    fromBridge({ type: "ready" });
    fromBridge({ type: "error" });
    expect(screen.getByRole("status")).toHaveTextContent(
      "This artifact has an error"
    );

    rerenderWith({ theme: "dark" });
    advance(50);
    expect(screen.queryByText("This artifact has an error")).toBeNull();
    advance(WIDGET_READY_TIMEOUT_MS);
    expect(frame()).not.toBeNull();
    fromBridge({ type: "ready" });
    expect(screen.queryByRole("status")).toBeNull();
  });

  test("shows a loader until the page's document is ready", () => {
    renderCard({ code: PAGE, page: true });
    expect(screen.getByRole("status")).toHaveAccessibleName(/loading/i);
    fromBridge({ type: "ready" });
    expect(screen.queryByRole("status")).toBeNull();
  });

  test("a page that leaves says so, and Reload page loads it again", () => {
    renderCard({ code: PAGE, page: true });
    const first = secret();
    fromBridge({ type: "ready" });
    fromBridge({ type: "leaving" });
    expect(frame()).toBeNull();
    expect(screen.getByRole("status")).toHaveTextContent(
      "This artifact stopped working"
    );

    fireEvent.click(screen.getByRole("button", { name: "Reload artifact" }));
    expect(secret()).not.toBe(first);
    expect(screen.queryByText("This artifact stopped working")).toBeNull();
    fromBridge({ type: "ready" });
    expect(frame()).toHaveAttribute("data-ready");
  });

  test("a link opens only after the user confirms it", () => {
    const open = jest.spyOn(window, "open").mockImplementation(() => null);
    renderCard({ code: PAGE, page: true });
    userActive = true;
    act(() => frame()!.focus());
    fromBridge({ type: "link", url: "https://example.com/docs" });
    expect(open).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Open link" }));
    expect(open).toHaveBeenCalledWith(
      "https://example.com/docs",
      "_blank",
      "noopener,noreferrer"
    );
    open.mockRestore();
  });
});
