import { createContext } from "react";
import mermaid from "mermaid";
import {
  act,
  deferred,
  fireEvent,
  render,
  screen,
  setupUser,
  waitFor,
  waitForHighlightedCode,
  within,
} from "@tests/setup/test-utils";
import { AnswerMarkdown } from "@/lib/answerText/components";
import MinimalMarkdown from "@/components/chat/MinimalMarkdown";
import { MarkdownFilePreview } from "@/sections/file-preview/MarkdownFilePreview";
import {
  renderMarkdown,
  useMarkdownComponents,
} from "@/lib/timeline/chat/message/messageComponents/markdownUtils";
import { downloadFile } from "@/lib/download";
import {
  dompurifyLoad,
  freshSource,
  setUpMermaidPage,
} from "@tests/setup/mermaidTestUtils";

jest.mock("mermaid", () =>
  jest.requireActual("@tests/setup/mermaidTestUtils").mermaidModuleMock()
);
jest.mock("dompurify", () =>
  jest.requireActual("@tests/setup/mermaidTestUtils").dompurifyModuleMock()
);

jest.mock("@/lib/download", () => ({ downloadFile: jest.fn() }));

const mockScrollContainer: {
  current:
    | {
        observeNearViewport: (
          target: Element,
          onChange: (near: boolean) => void
        ) => () => void;
      }
    | undefined;
} = { current: undefined };
jest.mock("@/lib/chatScroll/components/ScrollContainerContext", () => ({
  useOptionalScrollContainer: () => mockScrollContainer.current,
}));

const MockTheme = createContext("light");
jest.mock("next-themes", () => ({
  useTheme: () => ({
    resolvedTheme: jest.requireActual("react").useContext(MockTheme),
  }),
}));

const mockMermaid = jest.mocked(mermaid);

/** Whether a new block reports itself near the view at once. */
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

function fence(source: string): string {
  return "```mermaid\n" + source + "\n```";
}

beforeAll(() => {
  setUpMermaidPage();
  // jsdom has no pointer events or pointer capture.
  window.PointerEvent = class extends MouseEvent {
    readonly pointerId: number;
    constructor(type: string, init: PointerEventInit = {}) {
      super(type, init);
      this.pointerId = init.pointerId ?? 0;
    }
  } as unknown as typeof PointerEvent;
  Element.prototype.setPointerCapture = () => {};
  Element.prototype.releasePointerCapture = () => {};
});

beforeEach(() => {
  nearOnObserve = true;
  observers.length = 0;
  global.IntersectionObserver =
    MockIntersectionObserver as unknown as typeof IntersectionObserver;
  mockMermaid.render.mockImplementation(async (id: string, text: string) => {
    const title = /accTitle:\s*(.+)/.exec(text)?.[1];
    const description = /accDescr:\s*(.+)/.exec(text)?.[1];
    return {
      svg: `<svg id="${id}" viewBox="0 0 200 100">${
        title ? `<title>${title}</title>` : ""
      }${
        description ? `<desc>${description}</desc>` : ""
      }<text>rendered ${id}</text></svg>`,
      diagramType: "flowchart-v2",
    };
  });
});

function ReportMarkdown({ content }: { content: string }) {
  const components = useMarkdownComponents(undefined);
  return renderMarkdown(content, components);
}

describe.each([
  ["answers", (content: string) => <AnswerMarkdown content={content} />],
  [
    "MinimalMarkdown",
    (content: string) => <MinimalMarkdown content={content} />,
  ],
  [
    "MarkdownFilePreview",
    (content: string) => <MarkdownFilePreview text={content} />,
  ],
  [
    "deep research reports",
    (content: string) => <ReportMarkdown content={content} />,
  ],
])("in %s", (_, view) => {
  test("a closed fence renders as a diagram", async () => {
    render(view(fence(freshSource())));

    expect(
      await screen.findByRole("img", { name: "Diagram" })
    ).toBeInTheDocument();
  });

  test("an open fence stays code and renders nothing", async () => {
    render(view("```mermaid\n" + freshSource() + "\n"));

    await waitForHighlightedCode("mermaid");
    expect(screen.getByText(/A\d+ --> B/)).toBeInTheDocument();
    expect(screen.queryByRole("img", { name: "Diagram" })).toBeNull();
    expect(mockMermaid.render).not.toHaveBeenCalled();
  });
});

test("the diagram is labelled and described by the source's accTitle and accDescr", async () => {
  const user = setupUser();
  render(
    <AnswerMarkdown
      content={fence(
        freshSource(
          "\n  accTitle: Release pipeline\n  accDescr: Build, test, then deploy"
        )
      )}
    />
  );

  const diagram = await screen.findByRole("img", { name: "Release pipeline" });
  expect(diagram).toHaveAccessibleDescription("Build, test, then deploy");

  await user.click(screen.getByRole("button", { name: "Expand diagram" }));
  const dialog = await screen.findByRole("dialog");
  expect(
    within(dialog).getByRole("img", { name: "Release pipeline" })
  ).toHaveAccessibleDescription("Build, test, then deploy");
});

test("clicking the diagram opens the large view", async () => {
  const user = setupUser();
  render(<AnswerMarkdown content={fence(freshSource())} />);
  await screen.findByRole("img", { name: "Diagram" });

  await user.click(screen.getByTestId("mermaid-open"));

  expect(await screen.findByRole("dialog")).toBeInTheDocument();
});

test("a diagram without accDescr has no description", async () => {
  render(<AnswerMarkdown content={fence(freshSource())} />);

  const diagram = await screen.findByRole("img", { name: "Diagram" });
  expect(diagram).not.toHaveAttribute("aria-describedby");
});

test("a fence that closes mid-stream switches to the diagram once, in the same panel", async () => {
  const source = freshSource();
  const { rerender, container } = render(
    <AnswerMarkdown content={"```mermaid\n" + source} streaming />
  );
  const panel = container.querySelector(".opal-code-panel");
  expect(panel).not.toBeNull();

  rerender(<AnswerMarkdown content={fence(source)} streaming />);
  // Until the diagram is ready, the code stays: no placeholder in between.
  expect(screen.getByText(/A\d+ --> B/)).toBeInTheDocument();
  expect(
    container.querySelector(".opal-diagram-panel-view[data-pending]")
  ).toBeNull();

  await screen.findByRole("img", { name: "Diagram" });
  expect(container.querySelector(".opal-code-panel")).toBe(panel);
  rerender(<AnswerMarkdown content={fence(source) + "\n\nMore"} streaming />);
  rerender(
    <AnswerMarkdown content={fence(source) + "\n\nMore text"} streaming />
  );

  expect(screen.getByRole("img", { name: "Diagram" })).toBeInTheDocument();
  expect(mockMermaid.render).toHaveBeenCalledTimes(1);
});

test("a fence that closed earlier in a streaming answer is a diagram", async () => {
  const { container } = render(
    <AnswerMarkdown
      content={fence(freshSource()) + "\n\nThe diagram shows"}
      streaming
    />
  );

  expect(
    container.querySelector(".opal-diagram-panel-view[data-pending]")
  ).not.toBeNull();
  expect(
    await screen.findByRole("img", { name: "Diagram" })
  ).toBeInTheDocument();
});

test("a diagram renders only once its block nears the view", async () => {
  nearOnObserve = false;
  jest.useFakeTimers();
  try {
    render(<AnswerMarkdown content={fence(freshSource())} />);
    expect(screen.getByText("Loading diagram…")).toBeInTheDocument();
    await act(() => jest.runAllTimersAsync());
    expect(mockMermaid.render).not.toHaveBeenCalled();

    act(() => observers.forEach((observer) => observer.enter()));
    await act(() => jest.runAllTimersAsync());

    expect(screen.getByRole("img", { name: "Diagram" })).toBeInTheDocument();
    expect(mockMermaid.render).toHaveBeenCalledTimes(1);
  } finally {
    jest.useRealTimers();
  }
});

test("the toggle shows the source and then the diagram again", async () => {
  const user = setupUser();
  render(<AnswerMarkdown content={fence(freshSource())} />);
  await screen.findByRole("img", { name: "Diagram" });

  await user.click(screen.getByRole("button", { name: "Show code" }));
  expect(screen.queryByRole("img", { name: "Diagram" })).toBeNull();
  expect(screen.getByText(/A\d+ --> B/)).toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Show diagram" }));
  expect(screen.getByRole("img", { name: "Diagram" })).toBeInTheDocument();
});

test("copy copies the mermaid source", async () => {
  const user = setupUser();
  const source = freshSource();
  const writeText = jest
    .spyOn(navigator.clipboard, "writeText")
    .mockResolvedValue();
  render(<AnswerMarkdown content={fence(source)} />);
  await screen.findByRole("img", { name: "Diagram" });

  await user.click(screen.getByRole("button", { name: "Copy" }));

  await waitFor(() => expect(writeText).toHaveBeenCalledWith(source));
});

test("invalid syntax shows the code with a notice and Mermaid's message", async () => {
  mockMermaid.render.mockRejectedValue(
    new Error("Parse error on line 2:\nA -->\n-----^")
  );
  render(<AnswerMarkdown content={fence(freshSource())} />);

  const notice = await screen.findByRole("status");
  expect(notice).toHaveTextContent("Could not show this diagram");
  expect(notice).toHaveTextContent("Parse error on line 2");
  expect(screen.getByText(/A\d+ --> B/)).toBeInTheDocument();
  expect(screen.queryByRole("img", { name: "Diagram" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Show diagram" })).toBeNull();
  await waitForHighlightedCode("mermaid");
});

test("a render that fails to load shows the notice without a message", async () => {
  dompurifyLoad.fail = true;
  render(<AnswerMarkdown content={fence(freshSource())} />);

  const notice = await screen.findByRole("status");
  expect(notice).toHaveTextContent(/^Could not show this diagram$/);
  await waitForHighlightedCode("mermaid");
});

test("a theme error shows the notice without its developer message", async () => {
  const border = document.documentElement.style.getPropertyValue("--border-02");
  document.documentElement.style.removeProperty("--border-02");
  try {
    render(<AnswerMarkdown content={fence(freshSource())} />);

    const notice = await screen.findByRole("status");
    expect(notice).toHaveTextContent(/^Could not show this diagram$/);
    await waitForHighlightedCode("mermaid");
  } finally {
    document.documentElement.style.setProperty("--border-02", border);
  }
});

test("find in chat skips a diagram but searches a fence that is still open", async () => {
  const source = freshSource();
  const { container, rerender } = render(
    <AnswerMarkdown content={"```mermaid\n" + source} streaming />
  );
  const block = () =>
    container.querySelector("[data-testid=answer-code-block] > div");
  expect(block()).not.toHaveAttribute("data-chat-find-ignore");

  rerender(<AnswerMarkdown content={fence(source)} streaming />);

  expect(block()).toHaveAttribute("data-chat-find-ignore");
  await screen.findByRole("img", { name: "Diagram" });
});

test("a remounted diagram shows from the cache without rendering again", async () => {
  const content = fence(freshSource());
  const { unmount } = render(<AnswerMarkdown content={content} />);
  await screen.findByRole("img", { name: "Diagram" });
  unmount();

  render(<AnswerMarkdown content={content} />);

  expect(screen.getByRole("img", { name: "Diagram" })).toBeInTheDocument();
  expect(mockMermaid.render).toHaveBeenCalledTimes(1);
});

test("a remounted diagram drawn in an older interface font shows its new render", async () => {
  const content = fence(freshSource());
  const { unmount } = render(<AnswerMarkdown content={content} />);
  await screen.findByRole("img", { name: "Diagram" });
  unmount();
  document.documentElement.style.setProperty("--font-interface", "Serif");
  const serif = deferred<{ svg: string; diagramType: string }>();
  mockMermaid.render.mockImplementationOnce(() => serif.promise);
  try {
    render(<AnswerMarkdown content={content} />);
    await waitFor(() => expect(mockMermaid.render).toHaveBeenCalledTimes(2));
    await waitForHighlightedCode("mermaid");

    const [id] = mockMermaid.render.mock.calls[1]!;
    await act(async () => {
      serif.resolve({
        svg: `<svg id="${id}" viewBox="0 0 200 100"><text>serif</text></svg>`,
        diagramType: "flowchart-v2",
      });
    });
    expect(await screen.findByText("serif")).toBeInTheDocument();
  } finally {
    document.documentElement.style.removeProperty("--font-interface");
  }
});

test("a theme change renders the diagram again in the new theme", async () => {
  const content = fence(freshSource());
  const { rerender } = render(
    <MockTheme.Provider value="light">
      <AnswerMarkdown content={content} />
    </MockTheme.Provider>
  );
  await screen.findByRole("img", { name: "Diagram" });
  expect(mockMermaid.initialize).toHaveBeenLastCalledWith(
    expect.objectContaining({
      themeVariables: expect.objectContaining({ darkMode: false }),
    })
  );

  // As next-themes does, the page takes the theme's class.
  document.documentElement.classList.add("dark");
  try {
    rerender(
      <MockTheme.Provider value="dark">
        <AnswerMarkdown content={content} />
      </MockTheme.Provider>
    );

    // The light diagram stays on screen while the dark one renders.
    expect(screen.getByRole("img", { name: "Diagram" })).toBeInTheDocument();
    await waitFor(() => expect(mockMermaid.render).toHaveBeenCalledTimes(2));
    expect(mockMermaid.initialize).toHaveBeenLastCalledWith(
      expect.objectContaining({
        themeVariables: expect.objectContaining({ darkMode: true }),
      })
    );
    const lastId = mockMermaid.render.mock.calls[1]?.[0];
    await waitFor(() =>
      expect(screen.getByRole("img", { name: "Diagram" })).toHaveTextContent(
        `rendered ${lastId}`
      )
    );
  } finally {
    document.documentElement.classList.remove("dark");
  }
});

test("other code blocks render as code and load no Mermaid", async () => {
  const { container } = render(
    <AnswerMarkdown content={"```ts\nconst x = 1;\n```"} />
  );

  await waitForHighlightedCode("ts");
  expect(container.querySelector("pre code")).toHaveTextContent("const x = 1;");
  expect(screen.getByRole("button", { name: "Unwrap" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Show code" })).toBeNull();
  expect(container.querySelector("[data-chat-find-ignore]")).toBeNull();
  expect(mockMermaid.render).not.toHaveBeenCalled();
});

test("in the chat, a diagram waits for the transcript's own near-view check", async () => {
  const stop = jest.fn();
  const reports: ((near: boolean) => void)[] = [];
  mockScrollContainer.current = {
    observeNearViewport: (_: Element, onChange: (near: boolean) => void) => {
      reports.push(onChange);
      return stop;
    },
  };
  try {
    render(<AnswerMarkdown content={fence(freshSource())} />);
    expect(reports).toHaveLength(1);
    expect(observers).toHaveLength(0);

    act(() => reports[0]?.(true));

    expect(
      await screen.findByRole("img", { name: "Diagram" })
    ).toBeInTheDocument();
    // Near once is enough: the block stops watching.
    expect(stop).toHaveBeenCalled();
  } finally {
    mockScrollContainer.current = undefined;
  }
});

test("the pointer shortcut to the large view is hidden from assistive technology", async () => {
  render(<AnswerMarkdown content={fence(freshSource())} />);
  await screen.findByRole("img", { name: "Diagram" });

  const shortcut = screen.getByTestId("mermaid-open");
  expect(shortcut).toHaveAttribute("aria-hidden", "true");
  expect(shortcut).not.toHaveAttribute("role");
  expect(shortcut).not.toHaveAttribute("tabindex");
});

describe("the large view", () => {
  async function openViewer() {
    const user = setupUser();
    render(<AnswerMarkdown content={fence(freshSource())} />);
    await screen.findByRole("img", { name: "Diagram" });
    const expand = screen.getByRole("button", { name: "Expand diagram" });
    await user.click(expand);
    const dialog = await screen.findByRole("dialog");
    const viewport = within(dialog).getByTestId("mermaid-viewer");
    const canvas = within(viewport).getByRole("img", { name: "Diagram" });
    const zoomLevel = () =>
      Number.parseInt(
        within(dialog).getByTestId("mermaid-zoom-level").textContent ?? "",
        10
      );
    return { user, expand, dialog, viewport, canvas, zoomLevel };
  }

  test("buttons and keys zoom in and out, and Fit returns to the fitted view", async () => {
    const { user, dialog, canvas, zoomLevel } = await openViewer();
    const fitted = zoomLevel();
    const fittedTransform = canvas.style.transform;
    // jsdom has no layout, so the fitted view is the smallest zoom.
    expect(
      within(dialog).getByRole("button", { name: "Zoom out" })
    ).toBeDisabled();

    await user.click(within(dialog).getByRole("button", { name: "Zoom in" }));
    expect(zoomLevel()).toBeGreaterThan(fitted);
    await waitFor(() =>
      expect(canvas.style.transform).not.toBe(fittedTransform)
    );

    await user.keyboard("+");
    const zoomedIn = zoomLevel();
    expect(zoomedIn).toBeGreaterThan(fitted);
    await user.keyboard("-");
    expect(zoomLevel()).toBeLessThan(zoomedIn);

    await user.click(
      within(dialog).getByRole("button", { name: "Fit to view" })
    );
    expect(zoomLevel()).toBe(fitted);
    await waitFor(() => expect(canvas.style.transform).toBe(fittedTransform));
  });

  test("it opens no smaller than the diagram showed inline", async () => {
    const user = setupUser();
    render(<AnswerMarkdown content={fence(freshSource())} />);
    const inline = await screen.findByRole("img", { name: "Diagram" });
    // The diagram is 200 px wide; inline it shows 150 px wide.
    jest
      .spyOn(inline, "getBoundingClientRect")
      .mockReturnValue({ width: 150 } as DOMRect);

    await user.click(screen.getByRole("button", { name: "Expand diagram" }));

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByTestId("mermaid-zoom-level")).toHaveTextContent(
      "75%"
    );
  });

  test("Fit to view shows the whole diagram, smaller than inline if needed", async () => {
    const user = setupUser();
    render(<AnswerMarkdown content={fence(freshSource())} />);
    const inline = await screen.findByRole("img", { name: "Diagram" });
    jest
      .spyOn(inline, "getBoundingClientRect")
      .mockReturnValue({ width: 150 } as DOMRect);
    await user.click(screen.getByRole("button", { name: "Expand diagram" }));
    const dialog = await screen.findByRole("dialog");
    const zoomLevel = within(dialog).getByTestId("mermaid-zoom-level");
    expect(zoomLevel).toHaveTextContent("75%");

    // jsdom has no layout, so a fit is the smallest zoom.
    await user.click(
      within(dialog).getByRole("button", { name: "Fit to view" })
    );
    expect(zoomLevel).toHaveTextContent("10%");

    await user.keyboard("{Escape}");
    await user.click(screen.getByRole("button", { name: "Expand diagram" }));
    expect(
      within(await screen.findByRole("dialog")).getByTestId(
        "mermaid-zoom-level"
      )
    ).toHaveTextContent("75%");
  });

  test("zoom in stops at the largest zoom", async () => {
    const { user, dialog, zoomLevel } = await openViewer();
    const zoomIn = within(dialog).getByRole("button", { name: "Zoom in" });

    for (let step = 0; step < 30 && !zoomIn.hasAttribute("disabled"); step++)
      await user.click(zoomIn);

    expect(zoomIn).toBeDisabled();
    expect(zoomLevel()).toBe(800);
  });

  test("the wheel zooms without scrolling the page, Ctrl+wheel faster", async () => {
    const { viewport, zoomLevel } = await openViewer();
    const fitted = zoomLevel();

    const wheel = new WheelEvent("wheel", { deltaY: -100, cancelable: true });
    act(() => {
      viewport.dispatchEvent(wheel);
    });
    expect(wheel.defaultPrevented).toBe(true);
    await waitFor(() => expect(zoomLevel()).toBeGreaterThan(fitted));
    const afterWheel = zoomLevel();

    act(() => {
      viewport.dispatchEvent(
        new WheelEvent("wheel", {
          deltaY: -100,
          ctrlKey: true,
          cancelable: true,
        })
      );
    });
    await waitFor(() =>
      expect(zoomLevel() / afterWheel).toBeGreaterThan(afterWheel / fitted)
    );
  });

  test("a pinch zooms in", async () => {
    const { viewport, zoomLevel } = await openViewer();
    const fitted = zoomLevel();

    act(() => {
      fireEvent.pointerDown(viewport, {
        pointerId: 1,
        button: 0,
        clientX: 100,
        clientY: 100,
      });
      fireEvent.pointerDown(viewport, {
        pointerId: 2,
        button: 0,
        clientX: 120,
        clientY: 100,
      });
      fireEvent.pointerMove(viewport, {
        pointerId: 2,
        clientX: 200,
        clientY: 100,
      });
      fireEvent.pointerUp(viewport, { pointerId: 2 });
      fireEvent.pointerUp(viewport, { pointerId: 1 });
    });

    expect(zoomLevel()).toBeGreaterThan(fitted);
  });

  test("dragging pans; a right-button drag does not", async () => {
    const { viewport, canvas } = await openViewer();
    const [, x = 0, y = 0] =
      /translate\((-?[\d.]+)px, (-?[\d.]+)px\)/
        .exec(canvas.style.transform)
        ?.map(Number) ?? [];

    act(() => {
      fireEvent.pointerDown(viewport, {
        pointerId: 1,
        button: 2,
        clientX: 0,
        clientY: 0,
      });
      fireEvent.pointerMove(viewport, {
        pointerId: 1,
        clientX: 100,
        clientY: 100,
      });
      fireEvent.pointerDown(viewport, {
        pointerId: 2,
        button: 0,
        clientX: 10,
        clientY: 10,
      });
      fireEvent.pointerMove(viewport, {
        pointerId: 2,
        clientX: 50,
        clientY: 30,
      });
      fireEvent.pointerUp(viewport, { pointerId: 2 });
    });

    await waitFor(() =>
      expect(canvas.style.transform).toContain(
        `translate(${x + 40}px, ${y + 20}px)`
      )
    );
  });

  test("the arrow keys pan the focused view", async () => {
    const { user, viewport, canvas } = await openViewer();
    const before = canvas.style.transform;

    viewport.focus();
    await user.keyboard("{ArrowLeft}");

    await waitFor(() => expect(canvas.style.transform).not.toBe(before));
  });

  test("Download SVG saves the diagram", async () => {
    const { user, dialog } = await openViewer();

    await user.click(
      within(dialog).getByRole("button", { name: "Download SVG" })
    );

    expect(downloadFile).toHaveBeenCalledWith("diagram.svg", {
      content: expect.stringContaining("<svg"),
      mimeType: "image/svg+xml",
    });
  });

  test("Escape closes it and returns focus to the expand button", async () => {
    const { user, expand } = await openViewer();

    await user.keyboard("{Escape}");

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(expand).toHaveFocus();
  });
});
