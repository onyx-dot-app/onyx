import {
  isBareFileName,
  resolveFilePreviewFormat,
} from "@/lib/filePreview/format";

test.each([
  ["script.py", "text/x-python", { kind: "code", language: "python" }],
  [
    "page.html",
    "text/html",
    { kind: "code", language: "html", render: "html" },
  ],
  [
    "logo.svg",
    "image/svg+xml",
    { kind: "code", language: "xml", render: "svg" },
  ],
  [
    "logo.svg",
    "application/octet-stream",
    { kind: "code", language: "xml", render: "svg" },
  ],
  ["chart.png", "image/png", { kind: "image" }],
  ["report.pdf", "application/octet-stream", { kind: "pdf" }],
  ["data.csv", "text/plain", { kind: "csv" }],
  ["book.xlsx", "application/octet-stream", { kind: "spreadsheet" }],
  ["macros.xlsm", "application/octet-stream", { kind: "spreadsheet" }],
  [
    "renamed",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    { kind: "spreadsheet" },
  ],
  ["notes.md", "text/plain", { kind: "markdown" }],
  ["notes", "text/markdown; charset=utf-8", { kind: "markdown" }],
  ["letter.docx", "application/octet-stream", { kind: "office" }],
  // Legacy Word files have no previewer
  ["letter.doc", "application/msword", { kind: "unsupported" }],
  [
    "server.log",
    "application/octet-stream",
    { kind: "code", language: "plaintext" },
  ],
  ["config.json", "application/json", { kind: "code", language: "json" }],
  ["config.json", "text/plain", { kind: "code", language: "json" }],
  ["feed.xml", "text/plain", { kind: "code", language: "xml" }],
  // An extension wins over any MIME type, not only a plain text one
  ["config.json", "text/markdown", { kind: "code", language: "json" }],
  ["data.csv", "application/pdf", { kind: "csv" }],
  ["report.pdf", "image/png", { kind: "pdf" }],
  ["notes.txt", "text/plain", { kind: "code", language: "plaintext" }],
  ["deck.pptx", "application/octet-stream", { kind: "office" }],
  [
    "renamed",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    { kind: "office" },
  ],
  [
    "renamed",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    { kind: "office" },
  ],
  // Legacy PowerPoint files have no previewer
  ["deck.ppt", "application/vnd.ms-powerpoint", { kind: "unsupported" }],
  ["archive.zip", "application/zip", { kind: "unsupported" }],
])("%s (%s) previews as %j", (name, mimeType, expected) => {
  expect(resolveFilePreviewFormat(name, mimeType)).toEqual(expected);
});

describe("isBareFileName", () => {
  test.each(["dice_counts.csv", "chart.png", "notes.md", "report.pdf"])(
    "%s is a file",
    (href) => expect(isBareFileName(href)).toBe(true)
  );

  test.each([
    "example.com",
    "docs.onyx.app",
    "www.gov.md",
    "out/chart.png",
    "https://a.csv",
  ])("%s is not a bare file name", (href) =>
    expect(isBareFileName(href)).toBe(false)
  );
});
