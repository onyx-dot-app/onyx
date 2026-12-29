/**
 * A version that arrives live: the old view stays until the new one is
 * ready (Markdown and text), and the paper keeps its scroll position (also
 * a Word file, which mounts its view again). An explicit choice of version
 * shows the loader and starts at the top, as before co-editing.
 */
import { act, fireEvent, render, screen } from "@tests/setup/test-utils";
import type { ChatFilePreviewData } from "@/lib/filePreview/loadChatFilePreview";
import { resolveFilePreviewFormat } from "@/lib/filePreview/format";
import { highlightOf, type LiveChange } from "@/lib/library/live/highlight";
import { feedEntry } from "@/lib/library/live/testUtils";
import LibraryFileContent from "@/sections/library/LibraryFileContent";

const mockPreviews = new Map<string, Promise<ChatFilePreviewData>>();
jest.mock("@/lib/filePreview/loadChatFilePreview", () => ({
  ...jest.requireActual<typeof import("@/lib/filePreview/loadChatFilePreview")>(
    "@/lib/filePreview/loadChatFilePreview"
  ),
  loadChatFilePreview: (fileId: string) =>
    mockPreviews.get(fileId) ?? Promise.reject(new Error(fileId)),
}));

jest.mock("@/lib/docx/renderDocx", () => ({
  renderDocx: async () => {
    const body = document.createElement("div");
    body.textContent = "word pages";
    return { body, styles: document.createElement("style") };
  },
}));

jest.mock("@/lib/navigation/hooks", () => ({
  useAppPosition: () => ({
    linkToNewSession: () => ({ href: "/app", onClick: jest.fn() }),
  }),
}));

const META = "Nov 18";

const ASK_LINK = { href: "/app" as const, onClick: jest.fn() };

function markdown(text: string): ChatFilePreviewData {
  return {
    kind: "markdown",
    name: "Plan.md",
    mimeType: "text/markdown",
    text,
    size: text.length,
  };
}

function deferredPreview(fileId: string) {
  let resolve: (data: ChatFilePreviewData) => void = () => {};
  mockPreviews.set(
    fileId,
    new Promise((settle) => {
      resolve = settle;
    })
  );
  return resolve;
}

function view(
  fileName: string,
  mimeType: string,
  storedFileId: string,
  followLive = true,
  liveChange?: LiveChange
) {
  return (
    <LibraryFileContent
      askOnyxLink={ASK_LINK}
      followLive={followLive}
      highlight={
        liveChange
          ? highlightOf(
              resolveFilePreviewFormat(fileName, mimeType),
              liveChange
            )
          : null
      }
      fileName={fileName}
      mimeType={mimeType}
      storedFileId={storedFileId}
      meta={META}
    />
  );
}

function scrollCanvasTo(top: number): HTMLElement {
  const canvas = screen.getByTestId("library-scroll-canvas");
  canvas.scrollTop = top;
  fireEvent.scroll(canvas);
  return canvas;
}

beforeEach(() => mockPreviews.clear());

describe("LibraryFileContent, new version", () => {
  it("keeps the old Markdown and its scroll until the new one loads", async () => {
    mockPreviews.set("blob-1", Promise.resolve(markdown("first text")));
    const { rerender } = render(view("Plan.md", "text/markdown", "blob-1"));
    expect(await screen.findByText("first text")).toBeVisible();
    const canvas = scrollCanvasTo(240);

    const finish = deferredPreview("blob-2");
    rerender(view("Plan.md", "text/markdown", "blob-2"));
    // No loader: the old text stays on the same canvas.
    expect(screen.getByText("first text")).toBeVisible();
    expect(screen.getByTestId("library-scroll-canvas")).toBe(canvas);

    await act(async () => finish(markdown("second text")));
    expect(await screen.findByText("second text")).toBeVisible();
    expect(screen.getByTestId("library-scroll-canvas")).toBe(canvas);
    expect(canvas.scrollTop).toBe(240);
  });

  it("puts a Word file back at its scroll position after it loads", async () => {
    const word =
      "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
    for (const fileId of ["blob-1", "blob-2"])
      mockPreviews.set(
        fileId,
        Promise.resolve({
          kind: "docx",
          name: "Plan.docx",
          mimeType: word,
          buffer: new ArrayBuffer(3),
        })
      );
    const { rerender } = render(view("Plan.docx", word, "blob-1"));
    const first = await screen.findByTestId("library-scroll-canvas");
    scrollCanvasTo(320);

    rerender(view("Plan.docx", word, "blob-2"));
    const second = await screen.findByTestId("library-scroll-canvas");
    expect(second).not.toBe(first);
    expect(second.scrollTop).toBe(320);
  });

  it("shows the loader and the top for a version that is not live", async () => {
    mockPreviews.set("blob-1", Promise.resolve(markdown("first text")));
    const { rerender } = render(
      view("Plan.md", "text/markdown", "blob-1", false)
    );
    expect(await screen.findByText("first text")).toBeVisible();
    const canvas = scrollCanvasTo(240);

    const finish = deferredPreview("blob-2");
    rerender(view("Plan.md", "text/markdown", "blob-2", false));
    expect(screen.queryByText("first text")).toBeNull();
    expect(screen.queryByTestId("library-scroll-canvas")).toBeNull();

    await act(async () => finish(markdown("second text")));
    expect(await screen.findByText("second text")).toBeVisible();
    const next = screen.getByTestId("library-scroll-canvas");
    expect(next).not.toBe(canvas);
    expect(next.scrollTop).toBe(0);
  });

  it("starts at the top when the page stops following the newest version", async () => {
    mockPreviews.set("blob-3", Promise.resolve(markdown("newest text")));
    mockPreviews.set("blob-2", Promise.resolve(markdown("older text")));
    const { rerender } = render(view("Plan.md", "text/markdown", "blob-3"));
    expect(await screen.findByText("newest text")).toBeVisible();
    scrollCanvasTo(240);

    rerender(view("Plan.md", "text/markdown", "blob-2", false));
    expect(await screen.findByText("older text")).toBeVisible();
    expect(screen.getByTestId("library-scroll-canvas").scrollTop).toBe(0);

    // Back to the newest version: an explicit choice too.
    rerender(view("Plan.md", "text/markdown", "blob-3"));
    expect(await screen.findByText("newest text")).toBeVisible();
    expect(screen.getByTestId("library-scroll-canvas").scrollTop).toBe(0);
  });
});

/** The change row of v2: one changed unit at `key`. */
function changedAt(key: string, storedFileId = "blob-2"): LiveChange {
  const change = feedEntry(2).change;
  if (!change?.changes[0]) throw new Error("feedEntry has a change");
  return {
    storedFileId,
    change: { ...change, changes: [{ ...change.changes[0], key }] },
  };
}

function marks(): string[] {
  return Array.from(document.querySelectorAll("[data-library-change]")).map(
    (node) => node.textContent ?? ""
  );
}

describe("LibraryFileContent, change marks", () => {
  it("marks the new text only after it loads", async () => {
    mockPreviews.set("blob-1", Promise.resolve(markdown("first\n\nsecond")));
    const { rerender } = render(view("Plan.md", "text/markdown", "blob-1"));
    expect(await screen.findByText("first")).toBeVisible();

    const finish = deferredPreview("blob-2");
    const live = changedAt("lines:3+1");
    rerender(view("Plan.md", "text/markdown", "blob-2", true, live));
    // The old text is on screen: its lines are not the ones of the keys.
    expect(screen.getByText("second")).toBeVisible();
    expect(marks()).toEqual([]);

    await act(async () => finish(markdown("first\n\nnew second")));
    expect(await screen.findByText("new second")).toBeVisible();
    expect(marks()).toEqual(["new second"]);
  });

  it("marks nothing for the marks of a different stored file", async () => {
    mockPreviews.set("blob-2", Promise.resolve(markdown("one")));
    render(
      view(
        "Plan.md",
        "text/markdown",
        "blob-2",
        true,
        changedAt("lines:1+1", "blob-9")
      )
    );
    expect(await screen.findByText("one")).toBeVisible();
    expect(marks()).toEqual([]);
  });

  it("counts the line of the title, which shows above the paper", async () => {
    mockPreviews.set(
      "blob-2",
      Promise.resolve(markdown("# Title\n\nPara one\n\nPara two"))
    );
    render(
      view("Plan.md", "text/markdown", "blob-2", true, changedAt("lines:5+1"))
    );
    expect(await screen.findByText("Para two")).toBeVisible();
    expect(marks()).toEqual(["Para two"]);
  });

  it("marks a change of the title", async () => {
    mockPreviews.set(
      "blob-2",
      Promise.resolve(markdown("Intro\n\n# New *title*\n\nPara"))
    );
    render(
      view("Plan.md", "text/markdown", "blob-2", true, changedAt("lines:3+1"))
    );
    expect(await screen.findByText("Para")).toBeVisible();
    expect(marks()).toEqual(["New title"]);
  });

  it("marks nothing in a text with a lone CR, which the lines do not count", async () => {
    // The server counts 3 lines; the parser counts 4.
    mockPreviews.set("blob-2", Promise.resolve(markdown("a\rb\n## H1\n## H2")));
    render(
      view("Plan.md", "text/markdown", "blob-2", true, changedAt("lines:3+1"))
    );
    expect(await screen.findByText("H2")).toBeVisible();
    expect(marks()).toEqual([]);
  });

  it("marks nothing in a format with no plug-in", async () => {
    mockPreviews.set(
      "blob-2",
      Promise.resolve({
        kind: "code",
        name: "notes.txt",
        mimeType: "text/plain",
        language: "plaintext",
        text: "one",
        size: 3,
        lineCount: 1,
      })
    );
    render(
      view("notes.txt", "text/plain", "blob-2", true, changedAt("lines:1+1"))
    );
    expect(await screen.findByText("one")).toBeVisible();
    expect(marks()).toEqual([]);
  });
});
