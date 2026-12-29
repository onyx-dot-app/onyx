import { render, screen, waitFor } from "@tests/setup/test-utils";
import { fetchChatFile } from "@/lib/chat/svc";
import { renderDocx } from "@/lib/docx/renderDocx";
import type { FileHeroFile } from "@/lib/library/fileHero";
import LibraryFileHero from "@/sections/library/LibraryFileHero";

jest.mock("motion/react", () => ({
  ...jest.requireActual("motion/react"),
  useInView: () => true,
}));
jest.mock("@/lib/chat/svc", () => ({ fetchChatFile: jest.fn() }));
jest.mock("@/lib/docx/renderDocx", () => ({ renderDocx: jest.fn() }));
jest.mock("@/sections/library/LibraryPdfHero", () => ({
  __esModule: true,
  default: ({ width }: { width: number }) => (
    <div data-testid="pdf-first-page" data-width={width} />
  ),
}));

const FRAME_WIDTH = 300;

beforeAll(() => {
  // jsdom lays nothing out: give frames a width and a no-op observer
  Object.defineProperty(HTMLElement.prototype, "clientWidth", {
    configurable: true,
    get: () => FRAME_WIDTH,
  });
  if (!("ResizeObserver" in globalThis))
    Object.defineProperty(globalThis, "ResizeObserver", {
      configurable: true,
      value: class {
        observe() {}
        disconnect() {}
      },
    });
});

beforeEach(() => jest.mocked(fetchChatFile).mockReset());

let nextId = 0;
function heroFile(name: string, overrides: Partial<FileHeroFile> = {}) {
  nextId += 1;
  return {
    name,
    mimeType: null,
    fileId: `stored-${nextId}`,
    thumbnailFileId: null,
    size: 100,
    ...overrides,
  } satisfies FileHeroFile;
}

function serve(body: BodyInit) {
  jest.mocked(fetchChatFile).mockResolvedValue(new Response(body));
}

function heroSource(): string | null {
  return screen
    .getByTestId("library-file-hero")
    .getAttribute("data-hero-source");
}

test("a stored thumbnail shows as it is, with no file read", () => {
  const { container } = render(
    <LibraryFileHero
      file={heroFile("deck.pptx", { thumbnailFileId: "thumb-1" })}
    />
  );
  expect(heroSource()).toBe("thumbnail");
  expect(container.querySelector("img")?.getAttribute("src")).toContain(
    "thumb-1"
  );
  expect(fetchChatFile).not.toHaveBeenCalled();
});

test("an image shows itself", () => {
  const file = heroFile("photo.png", { mimeType: "image/png" });
  const { container } = render(<LibraryFileHero file={file} />);
  expect(container.querySelector("img")?.getAttribute("src")).toContain(
    file.fileId
  );
});

test("a CSV shows its first rows as a sheet", async () => {
  serve("team,engineers\nsearch,6\ncraft,7\n");
  render(<LibraryFileHero file={heroFile("capacity.csv")} />);
  expect(await screen.findByText("engineers")).toBeInTheDocument();
  expect(screen.getByText("craft")).toBeInTheDocument();
  expect(screen.getByRole("table", { hidden: true })).toBeInTheDocument();
  expect(fetchChatFile).toHaveBeenCalledWith(
    expect.any(String),
    "original",
    undefined
  );
});

test("a CSV of unknown size keeps its last row", async () => {
  serve("name,value\nitem,42\n");
  render(<LibraryFileHero file={heroFile("small.csv", { size: null })} />);
  expect(await screen.findByText("42")).toBeInTheDocument();
});

test("a large CSV cut inside a quoted field shows its whole rows", async () => {
  const body = `name,note\nitem,short\nlast,"${"x".repeat(70 * 1024)}"\n`;
  serve(body);
  render(
    <LibraryFileHero file={heroFile("notes.csv", { size: body.length })} />
  );
  expect(await screen.findByText("short")).toBeInTheDocument();
  expect(screen.queryByText("last")).not.toBeInTheDocument();
});

test("a large CSV cut at the end of a row keeps that row", async () => {
  const start = `name,note\nitem,"${"x".repeat(64 * 1024 - 18)}"\n`;
  expect(start).toHaveLength(64 * 1024);
  serve(`${start}after,row\n`);
  render(<LibraryFileHero file={heroFile("notes.csv", { size: null })} />);
  expect(await screen.findByText("item")).toBeInTheDocument();
  expect(screen.queryByText("after")).not.toBeInTheDocument();
});

test("an SVG with no .svg in its name draws from its text", async () => {
  serve("<svg xmlns='http://www.w3.org/2000/svg' />");
  const { container } = render(
    <LibraryFileHero file={heroFile("logo", { mimeType: "image/svg+xml" })} />
  );
  await waitFor(() =>
    expect(container.querySelector("img")?.getAttribute("src")).toMatch(
      /^data:image\/svg/
    )
  );
});

test("a workbook shows the first parsed sheet", async () => {
  serve(
    JSON.stringify({
      sheets: [
        { name: "Q1", csv: "Region,Revenue\nNorth,1200\n", truncated: false },
        { name: "Q2", csv: "Other,Sheet\n", truncated: false },
      ],
    })
  );
  render(<LibraryFileHero file={heroFile("pricing.xlsx")} />);
  expect(await screen.findByText("Revenue")).toBeInTheDocument();
  expect(screen.queryByText("Other")).not.toBeInTheDocument();
  expect(fetchChatFile).toHaveBeenCalledWith(
    expect.any(String),
    "parsed",
    undefined
  );
});

test("a text file shows its first lines on a page", async () => {
  serve("first line\nsecond line\n");
  render(<LibraryFileHero file={heroFile("notes.txt")} />);
  expect(await screen.findByText(/first line/)).toBeInTheDocument();
});

test("a markdown file renders its start", async () => {
  serve("# Roadmap\n\nShip the Library.\n");
  render(<LibraryFileHero file={heroFile("roadmap.md")} />);
  expect(
    await screen.findByRole("heading", { name: "Roadmap", hidden: true })
  ).toBeInTheDocument();
});

test("a PDF draws its first page at the frame's width", async () => {
  serve(new Blob(["%PDF-1.4"]));
  render(<LibraryFileHero file={heroFile("plan.pdf")} />);
  const page = await screen.findByTestId("pdf-first-page");
  expect(page.getAttribute("data-width")).toBe(String(FRAME_WIDTH));
});

test("a Word file draws its first page in a shadow root", async () => {
  serve(new Blob(["docx bytes"]));
  const body = document.createElement("div");
  body.textContent = "Quarterly memo";
  jest
    .mocked(renderDocx)
    .mockResolvedValue({ body, styles: document.createElement("div") });
  const { container } = render(
    <LibraryFileHero file={heroFile("memo.docx")} />
  );
  await waitFor(() => expect(renderDocx).toHaveBeenCalled());
  await waitFor(() =>
    expect(
      Array.from(container.querySelectorAll("div")).some((element) =>
        element.shadowRoot?.textContent?.includes("Quarterly memo")
      )
    ).toBe(true)
  );
});

test("a deck without a thumbnail shows its type, with no file read", () => {
  render(<LibraryFileHero file={heroFile("eng_status.pptx")} />);
  expect(heroSource()).toBe("none");
  expect(screen.getByText("PPTX")).toBeInTheDocument();
  expect(fetchChatFile).not.toHaveBeenCalled();
});

test("a file too large to draw shows its type, with no file read", () => {
  render(
    <LibraryFileHero file={heroFile("big.pdf", { size: 50 * 1024 * 1024 })} />
  );
  expect(screen.getByText("PDF")).toBeInTheDocument();
  expect(fetchChatFile).not.toHaveBeenCalled();
});

test("a file that fails to load shows its type", async () => {
  jest.mocked(fetchChatFile).mockRejectedValue(new Error("gone"));
  render(<LibraryFileHero file={heroFile("lost.csv")} />);
  expect(await screen.findByText("CSV")).toBeInTheDocument();
});
