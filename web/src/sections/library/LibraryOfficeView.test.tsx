import { fireEvent, render, screen, waitFor } from "@tests/setup/test-utils";
import { fileResponse } from "@tests/setup/fileResponse";
import { fetchChatFile } from "@/lib/chat/svc";
import { renderDocx } from "@/lib/docx/renderDocx";
import { FetchError } from "@/lib/fetcher";
import type { PptxDeck } from "@/lib/filePreview/slides";
import { AskOnyxLink } from "@/sections/library/LibraryFileFallback";
import LibraryOfficeView from "@/sections/library/LibraryOfficeView";

jest.mock("@/lib/chat/svc", () => ({ fetchChatFile: jest.fn() }));
jest.mock("@/lib/docx/renderDocx", () => ({ renderDocx: jest.fn() }));
jest.mock("@/sections/file-preview/PdfViewer", () => ({
  __esModule: true,
  default: () => <div data-testid="pdf-viewer" />,
}));
jest.mock("@/sections/file-preview/SlideDeckPreview", () => ({
  __esModule: true,
  default: ({ deck }: { deck: PptxDeck }) => (
    <div data-testid="slides">{`${deck.slides.length} slides`}</div>
  ),
}));

const DOCX_TYPE =
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document";

const notReady = new FetchError("Failed to load document.", 409, {
  error_code: "PREVIEW_NOT_READY",
  detail: "No stored preview",
});

function pdfResponse() {
  return fileResponse("%PDF-1.4", "application/pdf", "preview.pdf");
}

function renderOffice(fileName: string) {
  return render(
    <AskOnyxLink.Provider value={{ href: "/app", onClick: jest.fn() }}>
      <LibraryOfficeView fileName={fileName} storedFileId="blob-1" />
    </AskOnyxLink.Provider>
  );
}

beforeEach(() => {
  jest.mocked(fetchChatFile).mockReset();
  jest.mocked(renderDocx).mockReset();
});

test("a Word file renders as pages in the browser", async () => {
  jest
    .mocked(fetchChatFile)
    .mockResolvedValueOnce(fileResponse("PK-docx", DOCX_TYPE, "plan.docx"));
  const body = document.createElement("div");
  body.textContent = "Quarterly memo";
  jest
    .mocked(renderDocx)
    .mockResolvedValue({ body, styles: document.createElement("div") });

  renderOffice("plan.docx");

  const pages = await screen.findByTestId("library-file-docx");
  await waitFor(() =>
    expect(
      Array.from(pages.querySelectorAll("div")).some((element) =>
        element.shadowRoot?.textContent?.includes("Quarterly memo")
      )
    ).toBe(true)
  );
  expect(fetchChatFile).toHaveBeenCalledWith(
    "blob-1",
    "original",
    expect.anything()
  );
});

test("a Word file that the browser cannot render shows its stored PDF", async () => {
  jest
    .mocked(fetchChatFile)
    .mockResolvedValueOnce(fileResponse("PK-docx", DOCX_TYPE, "plan.docx"))
    .mockResolvedValueOnce(pdfResponse());
  jest.mocked(renderDocx).mockRejectedValue(new Error("bad docx"));

  renderOffice("plan.docx");

  expect(await screen.findByTestId("pdf-viewer")).toBeInTheDocument();
  expect(fetchChatFile).toHaveBeenLastCalledWith(
    "blob-1",
    "pdf",
    expect.anything()
  );
});

test("a .pptx deck shows as slides", async () => {
  const deck = { width_emu: 1, height_emu: 1, accents: [], slides: [{}, {}] };
  jest
    .mocked(fetchChatFile)
    .mockResolvedValueOnce(new Response(JSON.stringify(deck)));

  renderOffice("deck.pptx");

  expect(await screen.findByText("2 slides")).toBeVisible();
  expect(fetchChatFile).toHaveBeenCalledWith(
    "blob-1",
    "slides",
    expect.anything()
  );
});

test("a file with no stored PDF converts only on request", async () => {
  jest
    .mocked(fetchChatFile)
    .mockRejectedValueOnce(new Error("no slides"))
    .mockRejectedValueOnce(notReady)
    .mockResolvedValueOnce(pdfResponse());

  renderOffice("deck.pptx");

  expect(await screen.findByText("No preview yet")).toBeVisible();
  expect(screen.getByRole("link", { name: "Ask Onyx" })).toBeVisible();
  expect(fetchChatFile).toHaveBeenCalledTimes(2);
  fireEvent.click(screen.getByRole("button", { name: "Make a preview" }));
  expect(await screen.findByTestId("pdf-viewer")).toBeInTheDocument();
  expect(fetchChatFile).toHaveBeenLastCalledWith(
    "blob-1",
    "convertPdf",
    expect.any(AbortSignal)
  );
});
