import { useRef } from "react";
import { act, fireEvent, render, screen } from "@tests/setup/test-utils";
import ChatScrollContainer from "@/lib/chatScroll/components/ChatScrollContainer";
import WindowedRow from "@/lib/chatScroll/components/WindowedRow";
import { ScrollContainerProvider } from "@/lib/chatScroll/components/ScrollContainerContext";

const ROW_DISTANCE_PX = 400;

const resizeCallbacks = new Map<Element, () => void>();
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
      resizeCallbacks.set(target, () =>
        this.callback([], this as unknown as ResizeObserver)
      );
    }
    disconnect() {}
  } as unknown as typeof ResizeObserver;
});

afterEach(() => {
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
      adjustAnchor={() => {}}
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
  act(() => resizeCallbacks.get(root)?.());
  expect(screen.getByText("First message")).toBeInTheDocument();
  expect(screen.getByText("Second message")).toBeInTheDocument();
  expect(intersectionObservers).toBe(2);
});

test.each([
  { top: 100, expected: 100 },
  { top: 160, expected: 160 },
  { top: 250, expected: 280 },
  { top: 500, expected: 550 },
])(
  "only rows still above the reader at $top adjust the final position",
  ({ top, expected }) => {
    jest.spyOn(CSS, "supports").mockReturnValue(false);
    const heights = new Map<string, number>();
    render(
      <ChatScrollContainer>
        <WindowedRow id="message-1" pinned heightCache={heights}>
          First
        </WindowedRow>
        <WindowedRow id="message-2" pinned heightCache={heights}>
          Second
        </WindowedRow>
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
    fireEvent.pointerDown(view);
    view.scrollTop = 600;
    fireEvent.scroll(view);

    const resize = (row: HTMLElement, offset: number, height: number) => {
      Object.defineProperty(row, "offsetHeight", {
        configurable: true,
        value: height,
      });
      jest
        .spyOn(row, "getBoundingClientRect")
        .mockImplementation(
          () => new DOMRect(0, offset - view.scrollTop, 500, height)
        );
      act(() => resizeCallbacks.get(row)?.());
    };
    resize(screen.getByText("First"), 150, 10);
    resize(screen.getByText("First"), 150, 30);
    resize(screen.getByText("Second"), 350, 20);
    expect(view.scrollTop).toBe(600);
    view.scrollTop = top;
    fireEvent.scroll(view);
    fireEvent.pointerUp(window);
    fireEvent(view, new Event("scrollend"));
    expect(view.scrollTop).toBe(expected);
  }
);
