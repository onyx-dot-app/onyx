import { createContext } from "react";
import { act, fireEvent, render, screen } from "@tests/setup/test-utils";
import {
  WidgetCard,
  WidgetPromptContext,
  type WidgetPromptTarget,
  WIDGET_READY_TIMEOUT_MS,
  WIDGET_SEND_DELAY_MS,
} from "@/sections/chat/WidgetCard";
import type { WidgetState } from "@/lib/timeline/chat/hooks/packetProcessor";
import { downloadFile } from "@/lib/download";

jest.mock("@/lib/download", () => ({ downloadFile: jest.fn() }));
// The card shows code plain here; highlighting has its own tests.
jest.mock("@/lib/codeHighlight/hooks", () => ({
  useHighlightedLines: () => null,
}));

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

function target(overrides: Partial<WidgetPromptTarget> = {}) {
  return {
    responding: false,
    canQueue: true,
    send: jest.fn(),
    queue: jest.fn(),
    ...overrides,
  };
}

function renderCard({
  code = SVG,
  state = "complete",
  theme = "light",
  prompt = target(),
}: {
  code?: string;
  state?: WidgetState;
  theme?: string;
  prompt?: WidgetPromptTarget | null;
} = {}) {
  const ui = (props: { code: string; state: WidgetState; theme: string }) => (
    <MockTheme.Provider value={props.theme}>
      <WidgetPromptContext.Provider value={prompt}>
        <WidgetCard title="sales_chart" code={props.code} state={props.state} />
      </WidgetPromptContext.Provider>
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

/** A message from the visual's frame, as its bridge posts it. */
function fromFrame(data: unknown, source = frame()?.contentWindow) {
  act(() => {
    window.dispatchEvent(
      new MessageEvent("message", { data, origin: "null", source })
    );
  });
}

/** The user clicked into the frame, then the visual asked to send `text`. */
function askToSend(text: string) {
  act(() => frame()!.focus());
  fromFrame({ type: "prompt", text });
}

function advance(ms: number) {
  act(() => {
    jest.advanceTimersByTime(ms);
  });
}

const sendButton = () => screen.getByRole("button", { name: "Send" });
const promptRow = () => screen.queryByTestId("widget-prompt");

beforeEach(() => {
  jest.useFakeTimers();
  nearOnObserve = true;
  observers.length = 0;
  global.IntersectionObserver =
    MockIntersectionObserver as unknown as typeof IntersectionObserver;
  jest.mocked(downloadFile).mockClear();
});

afterEach(() => {
  jest.useRealTimers();
});

describe("while the code streams", () => {
  test("shows the amount written and the code on request, with no frame", () => {
    renderCard({ code: "<svg>".padEnd(2048, " "), state: "streaming" });
    expect(screen.getByText(/Drawing \u00B7 2/)).toBeVisible();
    expect(frame()).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Show code" }));
    expect(document.querySelector("pre")).toHaveTextContent("<svg>");
  });

  test("mounts the frame once the arguments are complete", () => {
    const { rerenderWith } = renderCard({ state: "streaming" });
    expect(frame()).toBeNull();
    rerenderWith({ state: "complete" });
    expect(frame()).not.toBeNull();
  });
});

describe("a complete visual", () => {
  test("mounts a sandboxed frame only near the view", () => {
    nearOnObserve = false;
    renderCard();
    expect(frame()).toBeNull();

    act(() => observers.at(-1)!.enter());
    const iframe = frame()!;
    expect(iframe.getAttribute("sandbox")).toBe("allow-scripts");
    expect(iframe.getAttribute("referrerpolicy")).toBe("no-referrer");
    expect(iframe.getAttribute("allow")).toBe("");
    expect(iframe.getAttribute("title")).toBe("sales_chart");
    const srcDoc = iframe.getAttribute("srcdoc")!;
    expect(srcDoc).toContain("Content-Security-Policy");
    expect(srcDoc).toContain(`${window.location.origin}/widget-libs/`);
    expect(srcDoc).toContain(SVG);
  });

  test("follows the visual's height, within limits", () => {
    renderCard();
    fromFrame({ type: "size", height: 320 });
    expect(frame()!.style.height).toBe("320px");
    fromFrame({ type: "size", height: 50_000 });
    expect(frame()!.style.height).toBe("1600px");
  });

  test("ignores a message from another frame or the page", () => {
    renderCard();
    fromFrame({ type: "size", height: 320 }, window);
    expect(frame()!.style.height).toBe("80px");
  });

  test("shows the code in place of a visual that did not load in time", () => {
    renderCard();
    advance(WIDGET_READY_TIMEOUT_MS);
    expect(screen.getByRole("status")).toHaveTextContent(
      "This visual did not load"
    );
    expect(frame()).toBeNull();
    expect(document.querySelector("pre")).toHaveTextContent("<svg");
  });

  test("a visual that said ready keeps its frame", () => {
    renderCard();
    fromFrame({ type: "ready" });
    advance(WIDGET_READY_TIMEOUT_MS * 2);
    expect(frame()).not.toBeNull();
    expect(screen.queryByRole("status")).toBeNull();
  });

  test("replaces a visual that navigated its frame", () => {
    renderCard();
    fromFrame({ type: "ready" });
    fireEvent.load(frame()!);
    expect(frame()).not.toBeNull();
    fireEvent.load(frame()!);
    expect(frame()).toBeNull();
    expect(screen.getByRole("status")).toHaveTextContent(
      "This visual tried to leave its frame"
    );
    expect(document.querySelector("pre")).toHaveTextContent("<svg");
  });

  test("shows a runtime error above the visual, which stays", () => {
    renderCard();
    fromFrame({ type: "ready" });
    fromFrame({
      type: "error",
      message: "d3 is not defined\n  at <anonymous>",
    });
    expect(screen.getByRole("status")).toHaveTextContent(
      "This visual has an error"
    );
    expect(screen.getByRole("status")).toHaveTextContent("d3 is not defined");
    expect(screen.getByRole("status")).not.toHaveTextContent("anonymous");
    expect(frame()).not.toBeNull();
  });

  test("the code toggle keeps the frame mounted", () => {
    renderCard();
    const iframe = frame();
    fireEvent.click(screen.getByRole("button", { name: "Show code" }));
    expect(document.querySelector("pre")).toHaveTextContent("<svg");
    expect(frame()).toBe(iframe);
    expect(iframe!.closest("[hidden]")).not.toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Show visual" }));
    expect(document.querySelector("pre")).toBeNull();
    expect(frame()).toBe(iframe);
    expect(iframe!.closest("[hidden]")).toBeNull();
  });

  test("downloads an SVG visual as <title>.svg", () => {
    renderCard();
    fireEvent.click(
      screen.getByRole("button", { name: "Download sales_chart.svg" })
    );
    expect(downloadFile).toHaveBeenCalledWith("sales_chart.svg", {
      content: expect.stringMatching(/^<svg[^>]*><style>:root \{/),
      mimeType: "image/svg+xml",
    });
  });

  test("downloads an HTML visual as <title>.html with its policy", () => {
    renderCard({ code: HTML });
    fireEvent.click(
      screen.getByRole("button", { name: "Download sales_chart.html" })
    );
    expect(downloadFile).toHaveBeenCalledWith("sales_chart.html", {
      content: expect.stringContaining("connect-src 'none'"),
      mimeType: "text/html",
    });
  });

  test("a theme change posts the theme and keeps the document", () => {
    const { rerenderWith } = renderCard();
    const iframe = frame()!;
    const srcDoc = iframe.getAttribute("srcdoc");
    const post = jest.spyOn(iframe.contentWindow!, "postMessage");
    fromFrame({ type: "ready" });
    advance(50);
    // The frame already has the theme it was built with.
    expect(post).not.toHaveBeenCalled();

    rerenderWith({ theme: "dark" });
    advance(50);
    expect(post).toHaveBeenCalledWith(
      { type: "theme", mode: "dark", variables: expect.any(Object) },
      "*"
    );
    expect(frame()).toBe(iframe);
    expect(iframe.getAttribute("srcdoc")).toBe(srcDoc);
  });
});

describe("a visual that did not finish", () => {
  test.each([
    ["stopped", "Stopped"],
    ["failed", "Could not draw this visual"],
  ] as const)(
    "a %s call shows its partial code and never mounts",
    (state, notice) => {
      renderCard({ code: "<svg><rect", state });
      expect(screen.getByRole("status")).toHaveTextContent(notice);
      expect(document.querySelector("pre")).toHaveTextContent("<svg><rect");
      expect(frame()).toBeNull();
    }
  );
});

describe("a message from the visual", () => {
  test("shows the exact text and sends it only on Send", () => {
    const prompt = target();
    renderCard({ code: HTML, prompt });
    askToSend("Plan a 3-day trip\n\nBudget: $2,000");

    expect(screen.getByTestId("widget-prompt-text").textContent).toBe(
      "Plan a 3-day trip\n\nBudget: $2,000"
    );
    expect(promptRow()).toHaveTextContent("33 characters");
    // Send waits, so a visual cannot put text under a click.
    expect(sendButton()).toBeDisabled();
    advance(WIDGET_SEND_DELAY_MS);
    expect(prompt.send).not.toHaveBeenCalled();

    fireEvent.click(sendButton());
    expect(prompt.send).toHaveBeenCalledWith(
      "Plan a 3-day trip\n\nBudget: $2,000"
    );
    expect(prompt.send).toHaveBeenCalledTimes(1);
    expect(prompt.queue).not.toHaveBeenCalled();
    expect(promptRow()).toBeNull();
  });

  test("Cancel closes the row and sends nothing", () => {
    const prompt = target();
    renderCard({ code: HTML, prompt });
    askToSend("Hello");
    advance(WIDGET_SEND_DELAY_MS);
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(promptRow()).toBeNull();
    expect(prompt.send).not.toHaveBeenCalled();
    expect(prompt.queue).not.toHaveBeenCalled();
  });

  test("needs the user in the frame", () => {
    renderCard({ code: HTML });
    fromFrame({ type: "prompt", text: "Hello" });
    expect(promptRow()).toBeNull();
  });

  test("shows nothing without a composer, as in a shared chat", () => {
    renderCard({ code: HTML, prompt: null });
    askToSend("Hello");
    expect(promptRow()).toBeNull();
  });

  test("refuses a text over 4,000 characters", () => {
    renderCard({ code: HTML });
    askToSend("a".repeat(4001));
    expect(promptRow()).toBeNull();
  });

  test("shows a long text whole", () => {
    renderCard({ code: HTML });
    const text = Array.from({ length: 80 }, (_, i) => `Line ${i + 1}`).join(
      "\n"
    );
    askToSend(text);
    expect(screen.getByTestId("widget-prompt-text").textContent).toBe(text);
  });

  test("sends the text that it shows, without hidden characters", () => {
    const prompt = target();
    renderCard({ code: HTML, prompt });
    askToSend("Pay\u200B Alice\u202E\u2066 $5\u{E0041}");
    const shown = screen.getByTestId("widget-prompt-text").textContent;
    expect(shown).toBe("Pay Alice $5");
    advance(WIDGET_SEND_DELAY_MS);
    fireEvent.click(sendButton());
    expect(prompt.send).toHaveBeenCalledWith(shown);
  });

  test("takes at most one request a second", () => {
    renderCard({ code: HTML });
    askToSend("First");
    askToSend("Second");
    expect(screen.getByTestId("widget-prompt-text").textContent).toBe("First");
  });

  test("a newer request replaces the text and holds Send again", () => {
    const prompt = target();
    renderCard({ code: HTML, prompt });
    askToSend("Budget: $1,000");
    advance(WIDGET_SEND_DELAY_MS);
    expect(sendButton()).toBeEnabled();

    askToSend("Budget: $9,000");
    expect(screen.getByTestId("widget-prompt-text").textContent).toBe(
      "Budget: $9,000"
    );
    expect(promptRow()).toHaveTextContent("The visual changed its message");
    expect(sendButton()).toBeDisabled();
    advance(WIDGET_SEND_DELAY_MS);
    fireEvent.click(sendButton());
    expect(prompt.send).toHaveBeenCalledWith("Budget: $9,000");
  });

  test("queues the message while a response runs", () => {
    const prompt = target({ responding: true });
    renderCard({ code: HTML, prompt });
    askToSend("Next step");
    expect(promptRow()).toHaveTextContent("Sends after the current response");
    advance(WIDGET_SEND_DELAY_MS);
    fireEvent.click(sendButton());
    expect(prompt.queue).toHaveBeenCalledWith("Next step");
    expect(prompt.send).not.toHaveBeenCalled();
  });

  test("holds Send while the queue cannot take the message", () => {
    const prompt = target({ responding: true, canQueue: false });
    renderCard({ code: HTML, prompt });
    askToSend("Next step");
    advance(WIDGET_SEND_DELAY_MS);
    expect(sendButton()).toBeDisabled();
    expect(promptRow()).toHaveTextContent(
      "This message cannot wait for the current response"
    );
  });
});
