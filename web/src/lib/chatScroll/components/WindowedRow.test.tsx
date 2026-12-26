import { useRef } from "react";
import { act, fireEvent, render, screen } from "@tests/setup/test-utils";
import ChatScrollContainer from "@/lib/chatScroll/components/ChatScrollContainer";
import WindowedRow from "@/lib/chatScroll/components/WindowedRow";
import { ScrollContainerProvider } from "@/lib/chatScroll/components/ScrollContainerContext";

const ROW_DISTANCE_PX = 400;

const resizeCallbacks = new Map<Element, ResizeObserverCallback>();

function notifyResize(...targets: Element[]) {
  const batches = new Map<ResizeObserverCallback, ResizeObserverEntry[]>();
  for (const target of targets) {
    const callback = resizeCallbacks.get(target);
    if (!callback) throw new Error("Expected an observed row");
    const batch = batches.get(callback) ?? [];
    batch.push({ target } as ResizeObserverEntry);
    batches.set(callback, batch);
  }
  for (const [callback, entries] of batches)
    callback(entries, {} as ResizeObserver);
}
const resizeTargets: Element[] = [];
let intersectionObservers = 0;
const originalIntersectionObserver = global.IntersectionObserver;
const originalResizeObserver = global.ResizeObserver;

beforeEach(() => {
  resizeCallbacks.clear();
  resizeTargets.length = 0;
  intersectionObservers = 0;
  // Native scroll anchoring, so rows make no scroll corrections.
  Object.defineProperty(window, "CSS", {
    value: { supports: () => true },
    configurable: true,
  });
  global.IntersectionObserver = class {
    constructor(
      private readonly callback: IntersectionObserverCallback,
      private readonly options?: IntersectionObserverInit
    ) {
      intersectionObservers++;
    }
    observe(target: Element) {
      const margin = Number.parseFloat(this.options?.rootMargin ?? "0");
      this.callback(
        [
          {
            target,
            isIntersecting: ROW_DISTANCE_PX <= margin,
          } as unknown as IntersectionObserverEntry,
        ],
        this as unknown as IntersectionObserver
      );
    }
    unobserve() {}
    disconnect() {}
  } as unknown as typeof IntersectionObserver;
  global.ResizeObserver = class {
    constructor(private readonly callback: ResizeObserverCallback) {}
    observe(target: Element) {
      resizeTargets.push(target);
      resizeCallbacks.set(target, this.callback);
    }
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
});

afterEach(() => {
  jest.restoreAllMocks();
  global.IntersectionObserver = originalIntersectionObserver;
  global.ResizeObserver = originalResizeObserver;
});

function Chat({ root }: { root: HTMLDivElement }) {
  const scrollContainerRef = useRef(root);
  const contentWrapperRef = useRef<HTMLDivElement>(null);
  return (
    <ScrollContainerProvider
      scrollContainerRef={scrollContainerRef}
      contentWrapperRef={contentWrapperRef}
      prepareReveal={() => undefined}
      releaseFollowing={() => {}}
      observeRowHeight={() => undefined}
    >
      <WindowedRow id="message-1" initiallyMounted heightCache={new Map()}>
        First message
      </WindowedRow>
      <WindowedRow id="message-2" initiallyMounted heightCache={new Map()}>
        Second message
      </WindowedRow>
    </ScrollContainerProvider>
  );
}

test("a row mounted while the chat was short stays mounted once the chat grows", () => {
  const root = document.createElement("div");
  let height = 100;
  Object.defineProperty(root, "clientHeight", { get: () => height });
  render(<Chat root={root} />);
  expect(screen.queryByText("First message")).not.toBeInTheDocument();
  expect(intersectionObservers).toBe(1);
  expect(resizeTargets.filter((target) => target === root)).toHaveLength(1);

  height = 720;
  act(() => notifyResize(root));
  expect(screen.getByText("First message")).toBeInTheDocument();
  expect(screen.getByText("Second message")).toBeInTheDocument();
  expect(intersectionObservers).toBe(2);
});

test.each([
  { top: 100, expected: 100 },
  { top: 140, expected: 140 },
  { top: 160, expected: 190 },
  { top: 250, expected: 280 },
  { top: 330, expected: 380 },
  { top: 500, expected: 550 },
])(
  "resizing two rows preserves the original content at offset $top",
  ({ top, expected }) => {
    const { view, resize, release } = renderResizingChat();
    resize("First", 10);
    resize("First", 30);
    resize("Second", 20);
    expect(view.scrollTop).toBe(600);
    release(top);
    expect(view.scrollTop).toBe(expected);
  }
);

test.each([
  { growth: [100], top: 600, expected: 700 },
  { growth: [60, 100], top: 600, expected: 700 },
  { growth: [100, 0], top: 600, expected: 600 },
  { growth: [100], top: 550, expected: 550 },
  { growth: [-40], top: 580, expected: 580 },
])(
  "a row ending at 590 with changes $growth keeps the reader at $top anchored",
  ({ growth, top, expected }) => {
    const { view, resize, release } = renderResizingChat();
    for (const delta of growth) resize("Third", delta);
    release(top);
    expect(view.scrollTop).toBe(expected);
  }
);

test("manual anchoring waits for a drag to finish and only applies once", () => {
  const { view, resize, release } = renderResizingChat();
  resize("First", 30);
  expect(view.scrollTop).toBe(600);
  release(600);
  expect(view.scrollTop).toBe(630);
  resize("First", 30);
  expect(view.scrollTop).toBe(630);
});

test("simultaneous resizes preserve an idle reader regardless of observer order", () => {
  const { view, release, resizeTogether } = renderResizingChat();
  release(600);
  resizeTogether({ Third: 20, First: 30 });
  expect(view.scrollTop).toBe(650);
});

test("only growth after passing a row contributes to the correction", () => {
  const { view, resize, release } = renderResizingChat();
  view.scrollTop = 500;
  resize("Third", 20);
  view.scrollTop = 700;
  resize("Third", 50);
  release(700);
  expect(view.scrollTop).toBe(730);
});

test("visible growth cannot shift the reference for later batches", () => {
  const { view, resize, release } = renderResizingChat();
  view.scrollTop = 100;
  resize("First", 100);
  view.scrollTop = 350;
  resize("Second", 20);
  release(350);
  expect(view.scrollTop).toBe(350);
});

function renderResizingChat() {
  jest.spyOn(CSS, "supports").mockReturnValue(false);
  const heights = new Map<string, number>();
  const rows = [
    { name: "First", bottom: 150, delta: 0 },
    { name: "Second", bottom: 320, delta: 0 },
    { name: "Third", bottom: 590, delta: 0 },
  ];
  jest.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(50);
  render(
    <ChatScrollContainer>
      {rows.map((row) => (
        <WindowedRow key={row.name} id={row.name} pinned heightCache={heights}>
          {row.name}
        </WindowedRow>
      ))}
    </ChatScrollContainer>
  );
  const view = screen.getByTestId("chat-scroll-container");
  Object.defineProperties(view, {
    clientHeight: { value: 400 },
    scrollHeight: { value: 1200 },
  });
  view.scrollTo = (options?: number | ScrollToOptions) => {
    if (typeof options === "object") view.scrollTop = options.top ?? 0;
  };
  for (const [index, row] of rows.entries()) {
    const element = screen.getByText(row.name);
    Object.defineProperty(element, "offsetHeight", {
      get: () => 50 + row.delta,
    });
    jest.spyOn(element, "getBoundingClientRect").mockImplementation(() => {
      const shift = rows
        .slice(0, index)
        .reduce((sum, prior) => sum + prior.delta, 0);
      return new DOMRect(
        0,
        row.bottom - 50 + shift - view.scrollTop,
        500,
        50 + row.delta
      );
    });
  }
  fireEvent.wheel(view);
  view.scrollTop = 600;
  fireEvent.scroll(view);
  fireEvent.pointerDown(view);
  function resizeTogether(changes: Record<string, number>) {
    const targets = Object.entries(changes).map(([name, delta]) => {
      const row = rows.find((item) => item.name === name);
      if (!row) throw new Error(name);
      row.delta = delta;
      return screen.getByText(name);
    });
    act(() => notifyResize(...targets));
  }
  return {
    view,
    resizeTogether,
    resize(name: string, delta: number) {
      resizeTogether({ [name]: delta });
    },
    release(top: number) {
      view.scrollTop = top;
      fireEvent.scroll(view);
      fireEvent.pointerUp(window);
      fireEvent(view, new Event("scrollend"));
    },
  };
}
