import { createRef, type ReactNode } from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import ChatScrollContainer, {
  ChatScrollContainerHandle,
} from "@/lib/chatScroll/components/ChatScrollContainer";
import { useRevealOnOpen } from "@/lib/chatScroll/hooks";
import { useOptionalScrollContainer } from "@/lib/chatScroll/components/ScrollContainerContext";

function OpenableRow() {
  const { rowRef, onToggle } = useRevealOnOpen();
  return (
    <div ref={rowRef} data-testid="openable-row">
      <button onClick={() => onToggle(true)}>Open</button>
      <button onClick={() => onToggle(false)}>Close</button>
    </div>
  );
}

/** A step inside a run card: toggling it releases the chat's following. */
function ContainedStep() {
  const scrollContainer = useOptionalScrollContainer();
  return (
    <button onClick={() => scrollContainer?.releaseFollowing()}>Step</button>
  );
}

const VIEWPORT_HEIGHT = 400;
/** Advance past the fallback for browsers without scrollend. */
const AFTER_INPUT_MS = 1000;

const originalScrollTo = Object.getOwnPropertyDescriptor(
  HTMLElement.prototype,
  "scrollTo"
);
let frames: FrameRequestCallback[] = [];

beforeEach(() => {
  jest.useFakeTimers();
  frames = [];
  jest.spyOn(window, "requestAnimationFrame").mockImplementation((callback) => {
    frames.push(callback);
    return frames.length;
  });
  Object.defineProperty(HTMLElement.prototype, "scrollTo", {
    configurable: true,
    writable: true,
    value: jest.fn(),
  });
});

afterEach(() => {
  jest.restoreAllMocks();
  jest.useRealTimers();
  if (originalScrollTo) {
    Object.defineProperty(HTMLElement.prototype, "scrollTo", originalScrollTo);
  } else {
    Reflect.deleteProperty(HTMLElement.prototype, "scrollTo");
  }
});

/** A chat at its end: 1000px of content in a 400px viewport. */
function renderChat({
  autoScroll = true,
  paused = false,
  onVisibility = jest.fn(),
  children = null as ReactNode,
} = {}) {
  const ref = createRef<ChatScrollContainerHandle>();
  const chat = (enabled: boolean, pause: boolean) => (
    <ChatScrollContainer
      ref={ref}
      sessionId="session"
      anchorSelector="#anchor"
      autoScroll={enabled}
      onScrollButtonVisibilityChange={onVisibility}
      pauseFollowing={pause}
    >
      <div id="anchor" />
      {children}
    </ChatScrollContainer>
  );
  const view = render(chat(autoScroll, paused));
  const container = screen.getByTestId("chat-scroll-container");
  let contentHeight = 1000;
  Object.defineProperties(container, {
    clientHeight: { get: () => VIEWPORT_HEIGHT },
    scrollHeight: { get: () => contentHeight },
  });
  container.scrollTo = jest.fn(
    (options?: ScrollToOptions | number, y?: number) => {
      const top = typeof options === "number" ? y : options?.top;
      if (top !== undefined) container.scrollTop = top;
    }
  );
  act(() => ref.current?.scrollToBottom("instant"));

  const flushFrames = () =>
    act(() => frames.splice(0).forEach((callback) => callback(0)));
  /** Runs frames 16ms apart until none is left, as an ease needs. */
  const flushEase = () => {
    const startedAt = performance.now();
    for (let step = 1; frames.length > 0 && step <= 500; step++) {
      const now = startedAt + step * 16;
      act(() => frames.splice(0).forEach((callback) => callback(now)));
    }
  };
  /** A growth above the viewport can move the browser's anchor in the same frame. */
  const grow = async (by: number, anchorShift = 0) => {
    await act(async () => {
      contentHeight += by;
      if (anchorShift) {
        container.scrollTop += anchorShift;
        fireEvent.scroll(container);
      }
      container.firstElementChild?.appendChild(document.createElement("div"));
      // Let the MutationObserver deliver its records before the frame.
      await Promise.resolve();
    });
    flushFrames();
  };
  /** The user scrolls: a wheel input, then the position changes. */
  const userScroll = (top: number) => {
    fireEvent.wheel(container);
    container.scrollTop = top;
    fireEvent.scroll(container);
    flushFrames();
  };
  /** The position changes with no input (a Firefox clamp, anchoring). */
  const layoutMove = (top: number) => {
    container.scrollTop = top;
    fireEvent.scroll(container);
    flushFrames();
  };
  const settleInput = () => act(() => jest.advanceTimersByTime(AFTER_INPUT_MS));
  const setFollowing = (enabled: boolean, pause = false) =>
    act(() => view.rerender(chat(enabled, pause)));
  return {
    ref,
    container,
    grow,
    flushEase,
    userScroll,
    layoutMove,
    settleInput,
    setFollowing,
  };
}

test("mounting with no messages starts no scroll", () => {
  const view = render(<ChatScrollContainer>{null}</ChatScrollContainer>);
  expect(HTMLElement.prototype.scrollTo).not.toHaveBeenCalled();
  view.unmount();
});

test("a shared chat becomes ready only after opening placement", () => {
  const chat = (ready: boolean) => (
    <ChatScrollContainer anchorSelector={ready ? "#message-1" : undefined}>
      {ready ? <div id="message-1" /> : null}
    </ChatScrollContainer>
  );
  const { rerender } = render(chat(false));
  const view = screen.getByTestId("chat-scroll-container");
  const content = view.firstElementChild;
  expect(content).not.toHaveAttribute("data-scroll-ready");
  Object.defineProperties(view, {
    scrollHeight: { value: 1000 },
    clientHeight: { value: 400 },
  });
  rerender(chat(true));
  expect(view.scrollTo).toHaveBeenCalledWith({ top: 600, behavior: "instant" });
  expect(content).toHaveAttribute("data-scroll-ready", "true");
});

test("a view at the end follows new content", async () => {
  const { container, grow } = renderChat();
  await grow(48);
  expect(container.scrollTop).toBe(648);
});

test("with auto-scroll off, growth does not move the view, nor does a later resume", async () => {
  const { container, grow, setFollowing } = renderChat({ autoScroll: false });
  await grow(48);
  expect(container.scrollTop).toBe(600);
  setFollowing(true);
  expect(container.scrollTop).toBe(600);
});

/** The chat's width changes, as when a side panel opens beside it. */
function resize(container: HTMLElement, width: number) {
  Object.defineProperty(container, "clientWidth", {
    configurable: true,
    get: () => width,
  });
}

test("with auto-scroll off, a width change that reflows the rows keeps a view at the end there", async () => {
  const { container, grow } = renderChat({ autoScroll: false });
  resize(container, 600);
  await grow(300);
  expect(container.scrollTop).toBe(900);
});

test("a width change does not move a reading view", async () => {
  const { container, grow, userScroll, settleInput } = renderChat();
  userScroll(100);
  settleInput();
  resize(container, 600);
  await grow(300);
  expect(container.scrollTop).toBe(100);
});

test("a user scroll up stops following", async () => {
  const { container, grow, userScroll, settleInput } = renderChat();
  userScroll(100);
  settleInput();
  await grow(48);
  expect(container.scrollTop).toBe(100);
});

test("a user scroll back to the end resumes following", async () => {
  const { container, grow, userScroll, settleInput } = renderChat();
  userScroll(100);
  userScroll(600);
  settleInput();
  await grow(48);
  expect(container.scrollTop).toBe(648);
});

test("a pause holds the view at the end, and the resume catches up", async () => {
  // The typewriter's drain pauses following without turning it off.
  const { container, grow, setFollowing } = renderChat({ paused: true });
  await grow(48);
  expect(container.scrollTop).toBe(600);
  setFollowing(true, false);
  expect(container.scrollTop).toBe(648);
});

test("a move with no input puts a following view back at the end", () => {
  const { container, layoutMove, settleInput } = renderChat();
  settleInput();
  layoutMove(300);
  expect(container.scrollTop).toBe(600);
});

test.each(["wheel", "focus"])(
  "%s interrupts a jump before its next frame",
  async (source) => {
    jest
      .spyOn(window, "matchMedia")
      .mockReturnValue({ matches: false } as MediaQueryList);
    const {
      ref,
      container,
      grow,
      userScroll,
      layoutMove,
      flushEase,
      settleInput,
    } = renderChat();
    userScroll(200);
    act(() => ref.current?.scrollToBottom("smooth"));
    expect(frames.length).toBeGreaterThan(0);
    expect(container.scrollTop).toBe(200);
    if (source === "wheel") fireEvent.wheel(container, { deltaY: -100 });
    else fireEvent.focusIn(container);
    layoutMove(100);
    flushEase();
    settleInput();
    await grow(48);
    expect(container.scrollTop).toBe(100);
  }
);

test("opening a row in an idle view at the end does not jump to the end after the click", async () => {
  const { container, grow, settleInput } = renderChat({
    children: <OpenableRow />,
  });
  settleInput();
  // The open row's top is at the top of the view and its bottom is below
  // it: no reveal move fits, and following would scroll past its top.
  jest
    .spyOn(container, "getBoundingClientRect")
    .mockReturnValue(new DOMRect(0, 0, 500, 400));
  jest
    .spyOn(screen.getByTestId("openable-row"), "getBoundingClientRect")
    .mockReturnValue(new DOMRect(0, 0, 500, 600));
  const open = screen.getByRole("button", { name: "Open" });
  fireEvent.pointerDown(open);
  fireEvent.pointerUp(open);
  fireEvent.click(open);
  await grow(200);
  settleInput();
  expect(container.scrollTop).toBe(600);
});

test("closing a step before its reveal keeps following the reply", async () => {
  jest
    .spyOn(window, "matchMedia")
    .mockReturnValue({ matches: false } as MediaQueryList);
  const { container, grow, settleInput } = renderChat({
    children: <OpenableRow />,
  });
  settleInput();
  const open = screen.getByRole("button", { name: "Open" });
  fireEvent.pointerDown(open);
  fireEvent.pointerUp(open);
  fireEvent.click(open);
  act(() => jest.advanceTimersByTime(1));
  const close = screen.getByRole("button", { name: "Close" });
  fireEvent.pointerDown(close);
  fireEvent.pointerUp(close);
  fireEvent.click(close);
  await grow(200);
  settleInput();
  expect(container.scrollTop).toBe(800);
});

test.each([false, true])(
  "reveals the fold unless the user scrolls first (%s)",
  (scrollsFirst) => {
    const { container, flushEase, userScroll, settleInput } = renderChat({
      children: <OpenableRow />,
    });
    jest
      .spyOn(window, "matchMedia")
      .mockReturnValue({ matches: false } as MediaQueryList);
    jest
      .spyOn(container, "getBoundingClientRect")
      .mockReturnValue(new DOMRect(0, 0, 500, 400));
    const row = screen.getByTestId("openable-row");
    // The row moves up as the view scrolls down; its bottom starts 60px
    // below the viewport.
    const startTop = container.scrollTop;
    jest
      .spyOn(row, "getBoundingClientRect")
      .mockImplementation(
        () => new DOMRect(0, 250 - (container.scrollTop - startTop), 500, 210)
      );
    fireEvent.click(screen.getByRole("button", { name: "Open" }));
    if (scrollsFirst) {
      act(() => jest.advanceTimersByTime(1));
      userScroll(500);
    }
    flushEase();
    settleInput();
    if (scrollsFirst) expect(container.scrollTop).toBe(500);
    // The ease stops with up to 0.5px still hidden.
    else
      expect(
        Math.abs(container.scrollTop - (startTop + 60))
      ).toBeLessThanOrEqual(0.5);
  }
);

test("a step whose run card closed before its reveal does not scroll", () => {
  const { container, flushEase, settleInput } = renderChat({
    children: <OpenableRow />,
  });
  jest
    .spyOn(window, "matchMedia")
    .mockReturnValue({ matches: false } as MediaQueryList);
  const startTop = container.scrollTop;
  jest
    .spyOn(container, "getBoundingClientRect")
    .mockReturnValue(new DOMRect(0, 0, 500, 400));
  const row = screen.getByTestId("openable-row");
  jest
    .spyOn(row, "getBoundingClientRect")
    .mockReturnValue(new DOMRect(0, 250, 500, 210));
  fireEvent.click(screen.getByRole("button", { name: "Open" }));
  row.setAttribute("inert", "");
  flushEase();
  settleInput();
  expect(container.scrollTop).toBe(startTop);
});

test("a contained step toggled during a fitting reveal keeps the view from following", async () => {
  const { container, flushEase, settleInput, grow } = renderChat({
    children: (
      <>
        <OpenableRow />
        <ContainedStep />
      </>
    ),
  });
  jest
    .spyOn(window, "matchMedia")
    .mockReturnValue({ matches: false } as MediaQueryList);
  jest
    .spyOn(container, "getBoundingClientRect")
    .mockReturnValue(new DOMRect(0, 0, 500, 400));
  jest
    .spyOn(screen.getByTestId("openable-row"), "getBoundingClientRect")
    .mockReturnValue(new DOMRect(0, 100, 500, 100));
  fireEvent.click(screen.getByRole("button", { name: "Open" }));
  act(() => jest.advanceTimersByTime(1));
  fireEvent.click(screen.getByRole("button", { name: "Step" }));
  flushEase();
  settleInput();
  await grow(48);
  expect(container.scrollTop).toBe(600);
});

test("two fitting reveals in quick succession keep the view following", async () => {
  const { container, flushEase, settleInput, grow } = renderChat({
    children: (
      <>
        <OpenableRow />
        <OpenableRow />
      </>
    ),
  });
  jest
    .spyOn(window, "matchMedia")
    .mockReturnValue({ matches: false } as MediaQueryList);
  jest
    .spyOn(container, "getBoundingClientRect")
    .mockReturnValue(new DOMRect(0, 0, 500, 400));
  for (const row of screen.getAllByTestId("openable-row")) {
    jest
      .spyOn(row, "getBoundingClientRect")
      .mockReturnValue(new DOMRect(0, 100, 500, 100));
  }
  const [first, second] = screen.getAllByRole("button", { name: "Open" });
  fireEvent.click(first!);
  act(() => jest.advanceTimersByTime(1));
  fireEvent.click(second!);
  flushEase();
  settleInput();
  await grow(48);
  expect(container.scrollTop).toBe(648);
});

test.each([1, 12, 32])(
  "a %ipx wheel step survives mutations and growth",
  async (step) => {
    const { container, userScroll, grow, settleInput } = renderChat();
    userScroll(600 - step);
    await grow(0);
    settleInput();
    expect(container.scrollTop).toBe(600 - step);
    await grow(48);
    expect(container.scrollTop).toBe(600 - step);
  }
);

test("a clamp during input does not resume following", async () => {
  const { container, userScroll, grow, layoutMove, settleInput } = renderChat();
  userScroll(500);
  await grow(-150);
  layoutMove(450);
  settleInput();
  await grow(150);
  expect(container.scrollTop).toBe(450);
});

test("input defers growth even when a layout event arrives first", async () => {
  const { container, grow, layoutMove, settleInput } = renderChat();
  fireEvent.wheel(container);
  await grow(24);
  layoutMove(600);
  expect(container.scrollTop).toBe(600);
  settleInput();
  expect(container.scrollTop).toBe(624);
});

test("growth smaller than the button threshold with auto-scroll off stays put", async () => {
  const { container, grow, setFollowing } = renderChat({ autoScroll: false });
  await grow(8);
  setFollowing(true);
  expect(container.scrollTop).toBe(600);
});

test("a mutation without layout change never writes the scroll position", async () => {
  const { container, grow } = renderChat();
  const scroll = jest.spyOn(container, "scrollTo").mockClear();
  await grow(0);
  expect(scroll).not.toHaveBeenCalled();
});

test("a pending wheel move takes priority even before its scroll event arrives", async () => {
  const { container, grow, settleInput } = renderChat();
  fireEvent.wheel(container, { deltaY: -12 });
  container.scrollTop = 588;
  await grow(30);
  settleInput();
  expect(container.scrollTop).toBe(588);
});

test("fractional trackpad steps can leave the end", async () => {
  const { container, grow, userScroll, settleInput } = renderChat();
  userScroll(599.5);
  userScroll(599);
  userScroll(598.5);
  settleInput();
  await grow(10);
  expect(container.scrollTop).toBe(598.5);
});

test("a held scrollbar defers all corrections until release", async () => {
  const { container, grow, settleInput } = renderChat();
  const scroll = jest.spyOn(container, "scrollTo").mockClear();
  fireEvent.pointerDown(container);
  await grow(32);
  settleInput();
  fireEvent.scroll(container);
  expect(scroll).not.toHaveBeenCalled();
  fireEvent.pointerUp(window);
  settleInput();
  expect(container.scrollTop).toBe(632);
});

test("scrollend catches up after momentum returns to the end", async () => {
  const { container, userScroll, layoutMove, grow } = renderChat();
  userScroll(420);
  for (const top of [455, 511, 569, 590, 599, 600]) {
    act(() => jest.advanceTimersByTime(120));
    layoutMove(top);
  }
  await grow(30);
  expect(container.scrollTop).toBe(600);
  fireEvent(container, new Event("scrollend"));
  expect(container.scrollTop).toBe(630);
});

test("native anchoring during input preserves following through a pause", async () => {
  const { container, setFollowing, grow, settleInput } = renderChat({
    paused: true,
  });
  await grow(30);
  fireEvent.pointerDown(container);
  await grow(60, 60);
  expect(container.scrollTop).toBe(660);
  fireEvent.pointerUp(window);
  settleInput();
  setFollowing(true);
  expect(container.scrollTop).toBe(690);
});

test.each(["keyboard", "touch", "focus"])(
  "%s scrolling during a pause prevents catch-up",
  async (source) => {
    const { container, layoutMove, setFollowing, grow, settleInput } =
      renderChat({ paused: true });
    if (source === "keyboard") fireEvent.keyDown(container, { key: "ArrowUp" });
    if (source === "touch") fireEvent.touchMove(container);
    if (source === "focus") fireEvent.focusIn(container);
    layoutMove(592);
    await grow(12);
    settleInput();
    setFollowing(true);
    expect(container.scrollTop).toBe(592);
  }
);

test("a send stops at the user message of a tall turn", async () => {
  const { container, ref, userScroll, flushEase, grow } = renderChat();
  userScroll(0);
  const anchor = container.querySelector("#anchor");
  if (!anchor) throw new Error("Missing user message");
  jest
    .spyOn(anchor, "getBoundingClientRect")
    .mockReturnValue(new DOMRect(0, 350, 500, 80));
  act(() => ref.current?.scrollToNewTurn());
  flushEase();
  await grow(200);
  expect(container.scrollTop).toBe(334);
});

test.each([
  { autoScroll: true, paused: false },
  { autoScroll: false, paused: false },
  { autoScroll: false, paused: true },
])(
  "a jump catches up once with auto-scroll $autoScroll and pause $paused",
  async ({ autoScroll, paused }) => {
    const { container, ref, userScroll, flushEase, grow } = renderChat({
      autoScroll,
      paused,
    });
    userScroll(100);
    act(() => ref.current?.scrollToBottom());
    await grow(80);
    flushEase();
    await act(async () => {});
    expect(container.scrollTop).toBe(680);
    await grow(40);
    expect(container.scrollTop).toBe(autoScroll ? 720 : 680);
  }
);

test("the jump button and following have independent thresholds", async () => {
  const onVisibility = jest.fn();
  const { container, userScroll, grow, settleInput } = renderChat({
    onVisibility,
  });
  const content = container.firstElementChild;
  if (!content) throw new Error("Missing content");
  jest
    .spyOn(container, "getBoundingClientRect")
    .mockReturnValue(new DOMRect(0, 0, 500, VIEWPORT_HEIGHT));
  jest
    .spyOn(content, "getBoundingClientRect")
    .mockImplementation(
      () => new DOMRect(0, -container.scrollTop, 500, container.scrollHeight)
    );
  userScroll(588);
  settleInput();
  await grow(12);
  expect(onVisibility).toHaveBeenLastCalledWith(false);
  expect(container.scrollTop).toBe(588);
  await grow(20);
  expect(onVisibility).toHaveBeenLastCalledWith(true);
});

test("returning to the end after a collapse and expansion resumes following", async () => {
  const { container, userScroll, layoutMove, grow, settleInput } = renderChat();
  userScroll(500);
  settleInput();
  await grow(-150);
  layoutMove(450);
  await grow(150);
  userScroll(600);
  settleInput();
  await grow(30);
  expect(container.scrollTop).toBe(630);
});

test.each([100, 490])(
  "a stationary press at x=%i cannot resume following on reflow",
  async (clientX) => {
    const { container, grow, userScroll, settleInput } = renderChat();
    userScroll(588);
    settleInput();
    Object.defineProperty(container, "clientWidth", { value: 480 });
    fireEvent(
      container,
      new MouseEvent("pointerdown", { clientX, clientY: 350, bubbles: true })
    );
    // Content above grows by 100px and content below shrinks by 50px.
    // Chromium exposes the new maximum before it dispatches scroll.
    container.scrollTop = 650;
    await grow(50);
    fireEvent(window, new MouseEvent("pointerup", { clientX, clientY: 350 }));
    fireEvent.scroll(container);
    settleInput();
    await grow(100);
    expect(container.scrollTop).toBe(650);
  }
);

test.each([
  { clientLeft: 0, clientX: 490 },
  { clientLeft: 20, clientX: 10 },
])(
  "a drag in the scrollbar at x=$clientX resumes following during growth",
  async ({ clientLeft, clientX }) => {
    const { container, userScroll, grow, settleInput } = renderChat();
    Object.defineProperties(container, {
      clientLeft: { value: clientLeft },
      clientWidth: { value: 480 },
    });
    userScroll(400);
    settleInput();
    fireEvent(
      container,
      new MouseEvent("pointerdown", { clientX, bubbles: true })
    );
    await grow(100, 300);
    expect(container.scrollTop).toBe(700);
    fireEvent(window, new MouseEvent("pointerup", { clientX, clientY: 150 }));
    settleInput();
    await grow(40);
    expect(container.scrollTop).toBe(740);
  }
);

test.each(["before scroll", "after scroll", "after release"])(
  "a track click releases following when content grows %s",
  async (when) => {
    const { container, grow, settleInput } = renderChat();
    Object.defineProperty(container, "clientWidth", { value: 480 });
    const point = { clientX: 490, clientY: 30, bubbles: true };
    fireEvent(container, new MouseEvent("pointerdown", point));
    container.scrollTop = 200;
    if (when === "before scroll") await grow(50);
    fireEvent.scroll(container);
    if (when === "after scroll") await grow(50);
    fireEvent(window, new MouseEvent("pointerup", point));
    settleInput();
    await grow(100);
    expect(container.scrollTop).toBe(200);
  }
);

test("a track click that reaches the end before growth resumes following", async () => {
  const { container, userScroll, grow, settleInput } = renderChat();
  Object.defineProperty(container, "clientWidth", { value: 480 });
  userScroll(400);
  settleInput();
  const point = { clientX: 490, clientY: 390, bubbles: true };
  fireEvent(container, new MouseEvent("pointerdown", point));
  container.scrollTop = 600;
  fireEvent.scroll(container);
  await grow(50);
  fireEvent(window, new MouseEvent("pointerup", point));
  settleInput();
  expect(container.scrollTop).toBe(650);
});

test.each(["pointerup", "pointercancel"])(
  "a different pointer's %s cannot release a held chat",
  async (end) => {
    const { container, grow, settleInput } = renderChat();
    function pointer(type: string, pointerId: number) {
      fireEvent(
        container,
        Object.assign(new MouseEvent(type, { bubbles: true }), { pointerId })
      );
    }
    pointer("pointerdown", 1);
    pointer("pointerdown", 2);
    await grow(80);
    pointer(end, 2);
    settleInput();
    expect(container.scrollTop).toBe(600);
    pointer("pointerup", 1);
    settleInput();
    expect(container.scrollTop).toBe(680);
  }
);
