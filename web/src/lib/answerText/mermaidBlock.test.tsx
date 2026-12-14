import mermaid from "mermaid";
import {
  act,
  fireEvent,
  render,
  screen,
  setupUser,
  waitFor,
  waitForHighlightedCode,
  within,
} from "@tests/setup/test-utils";
import { createContext } from "react";
import { AnswerMarkdown } from "@/lib/answerText/components";

jest.mock("mermaid", () => ({
  __esModule: true,
  default: { initialize: jest.fn(), parse: jest.fn(), render: jest.fn() },
}));

const MockTheme = createContext("light");
jest.mock("next-themes", () => ({
  useTheme: () => ({
    resolvedTheme: jest.requireActual("react").useContext(MockTheme),
  }),
}));

const mockMermaid = jest.mocked(mermaid);

let sourceCount = 0;
/** Source no other test rendered, so the shared render cache misses. */
function freshSource(extra = ""): string {
  sourceCount += 1;
  return `flowchart TD\n  A${sourceCount} --> B${extra}`;
}

function fence(source: string): string {
  return "```mermaid\n" + source + "\n```";
}

beforeAll(() => {
  // jsdom has no pointer capture.
  Element.prototype.setPointerCapture = () => {};
});

beforeEach(() => {
  mockMermaid.parse.mockResolvedValue({
    diagramType: "flowchart-v2",
    config: {},
  });
  mockMermaid.render.mockImplementation(async (id: string, text: string) => {
    const title = /accTitle:\s*(.+)/.exec(text)?.[1];
    return {
      svg: `<svg id="${id}" viewBox="0 0 200 100">${
        title ? `<title>${title}</title>` : ""
      }<text>rendered ${id}</text></svg>`,
      diagramType: "flowchart-v2",
    };
  });
});

test("a closed mermaid fence renders as a diagram", async () => {
  render(<AnswerMarkdown content={fence(freshSource())} />);

  const diagram = await screen.findByRole("img", { name: "Diagram" });
  expect(diagram.querySelector("svg")).not.toBeNull();
  expect(mockMermaid.render).toHaveBeenCalledTimes(1);
});

test("the diagram is labelled with the source's accTitle", async () => {
  render(
    <AnswerMarkdown
      content={fence(freshSource("\n  accTitle: Release pipeline"))}
    />
  );

  expect(
    await screen.findByRole("img", { name: "Release pipeline" })
  ).toBeInTheDocument();
});

test("an open fence in a streaming answer stays code", async () => {
  const source = freshSource();
  render(<AnswerMarkdown content={"```mermaid\n" + source + "\n"} streaming />);

  expect(screen.getByText(/A\d+ --> B/)).toBeInTheDocument();
  expect(screen.queryByRole("img")).toBeNull();
  expect(mockMermaid.parse).not.toHaveBeenCalled();
  await waitForHighlightedCode("mermaid");
});

test("a fence that closes mid-stream switches to the diagram once", async () => {
  const source = freshSource();
  const { rerender, container } = render(
    <AnswerMarkdown content={"```mermaid\n" + source} streaming />
  );
  expect(screen.getByText(/A\d+ --> B/)).toBeInTheDocument();

  rerender(<AnswerMarkdown content={fence(source)} streaming />);
  // Until the diagram is ready, the code stays: no placeholder in between.
  expect(screen.getByText(/A\d+ --> B/)).toBeInTheDocument();
  expect(container.querySelector(".answer-mermaid-pending")).toBeNull();

  await screen.findByRole("img", { name: "Diagram" });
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

  expect(container.querySelector(".answer-mermaid-pending")).not.toBeNull();
  expect(
    await screen.findByRole("img", { name: "Diagram" })
  ).toBeInTheDocument();
});

test("the toggle shows the source and then the diagram again", async () => {
  const user = setupUser();
  render(<AnswerMarkdown content={fence(freshSource())} />);
  await screen.findByRole("img", { name: "Diagram" });

  await user.click(screen.getByRole("button", { name: "Show code" }));
  expect(screen.queryByRole("img")).toBeNull();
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

test("invalid syntax shows the code with a notice and leaves no stray nodes", async () => {
  mockMermaid.parse.mockRejectedValue(
    new Error("Parse error on line 2:\nA -->\n-----^")
  );
  const { container } = render(
    <AnswerMarkdown content={fence(freshSource())} />
  );

  expect(
    await screen.findByText("Couldn't render this diagram")
  ).toBeInTheDocument();
  expect(screen.getByText("Parse error on line 2")).toBeInTheDocument();
  expect(screen.getByText(/A\d+ --> B/)).toBeInTheDocument();
  expect(screen.queryByRole("img")).toBeNull();
  expect(screen.queryByRole("button", { name: "Show diagram" })).toBeNull();
  expect(
    Array.from(document.body.children).filter(
      (child) => child !== container && !child.hasAttribute("aria-hidden")
    )
  ).toHaveLength(0);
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
});

test("other code blocks render as before and load no Mermaid", async () => {
  render(<AnswerMarkdown content={"```ts\nconst x = 1;\n```"} />);

  expect(screen.getByText("const x = 1;")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Unwrap" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Show code" })).toBeNull();
  expect(mockMermaid.parse).not.toHaveBeenCalled();
  await waitForHighlightedCode("ts");
});

test("the large view zooms, closes on Escape and returns focus", async () => {
  const user = setupUser();
  render(<AnswerMarkdown content={fence(freshSource())} />);
  await screen.findByRole("img", { name: "Diagram" });
  const expand = screen.getByRole("button", { name: "Expand diagram" });

  await user.click(expand);
  const dialog = await screen.findByRole("dialog");
  const canvas = within(dialog).getByRole("img", { name: "Diagram" });
  const transform = () => canvas.style.transform;
  const fitted = transform();

  await user.click(within(dialog).getByRole("button", { name: "Zoom in" }));
  const zoomedIn = transform();
  expect(zoomedIn).not.toBe(fitted);

  await user.keyboard("-");
  expect(transform()).not.toBe(zoomedIn);
  await user.keyboard("0");
  expect(transform()).toBe(fitted);

  fireEvent.wheel(within(dialog).getByTestId("mermaid-viewer"), {
    deltaY: -100,
  });
  expect(transform()).not.toBe(fitted);

  const download = within(dialog).getByRole("link", { name: "Download SVG" });
  expect(download).toHaveAttribute("download", "diagram.svg");
  expect(decodeURIComponent(download.getAttribute("href") ?? "")).toContain(
    "<svg"
  );

  await user.keyboard("{Escape}");
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(expand).toHaveFocus();
});

test("dragging the large view pans the diagram", async () => {
  const user = setupUser();
  render(<AnswerMarkdown content={fence(freshSource())} />);
  await screen.findByRole("img", { name: "Diagram" });
  await user.click(screen.getByRole("button", { name: "Expand diagram" }));
  const dialog = await screen.findByRole("dialog");
  const viewport = within(dialog).getByTestId("mermaid-viewer");
  const canvas = within(dialog).getByRole("img", { name: "Diagram" });
  const before = canvas.style.transform;

  act(() => {
    fireEvent.pointerDown(viewport, { pointerId: 1, clientX: 10, clientY: 10 });
    fireEvent.pointerMove(viewport, { pointerId: 1, clientX: 50, clientY: 30 });
    fireEvent.pointerUp(viewport, { pointerId: 1 });
  });

  expect(canvas.style.transform).not.toBe(before);
});
