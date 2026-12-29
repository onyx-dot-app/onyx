import mime from "mime";
import {
  joinChunks,
  readBoundedBytes,
  readBoundedResponseChunks,
} from "@/lib/fetchUtils";
import { fetchChatFile } from "@/lib/chat/svc";
import { FetchError } from "@/lib/fetcher";
import { parseSpreadsheetPreview } from "@/lib/csv";
import { loadDeck, type PptxDeck } from "@/lib/filePreview/slides";
import type { SpreadsheetSheet } from "@/lib/types";
import {
  resolveFilePreviewFormat,
  type FilePreviewFormat,
} from "@/lib/filePreview/format";
import {
  parseContentDispositionFileName,
  withMimeTypeExtension,
} from "@/lib/filePreview/fileName";

const MB = 1024 * 1024;
// The most bytes a preview of a stored file reads. A larger file shows a
// download instead.
const PREVIEW_BYTE_LIMITS = {
  text: 5 * MB,
  pdf: 100 * MB,
};

// The server cannot make a PDF of a Word or PowerPoint file
const PREVIEW_UNAVAILABLE_ERROR_CODE = "PREVIEW_UNAVAILABLE";
const PREVIEW_NOT_READY_ERROR_CODE = "PREVIEW_NOT_READY";

// A larger Word file previews from its PDF, not in the browser
const MAX_BROWSER_DOCX_BYTES = 20 * MB;
const BROWSER_DOCX_NAME = /\.docx$/i;
const BROWSER_DECK_NAME = /\.pptx$/i;

/** How a Word or PowerPoint file loads for its preview. */
export interface ChatFilePreviewOptions {
  /**
   * `pdf` (default): the server's PDF of the file. `browser`: a Word file
   * loads its own bytes (`docx`) and a .pptx deck its slides (`deck`), for
   * a host that renders them in the browser; a file that cannot render
   * there loads its PDF.
   */
  office?: "pdf" | "browser";
  /**
   * True (default): without a stored PDF, the server converts the file,
   * which starts a sandbox. False: the load returns `notReady`, and the
   * host converts on request (`convertChatFilePreview`).
   */
  autoConvert?: boolean;
}

interface ChatFileIdentity {
  name: string;
  mimeType: string;
}

/** A chat file, loaded for its preview. */
export type ChatFilePreviewData = ChatFileIdentity &
  (
    | {
        kind: "code";
        language: string;
        render?: "html" | "svg";
        text: string;
        size: number;
        lineCount: number;
      }
    | { kind: "markdown"; text: string; size: number }
    | { kind: "csv"; sheets: [SpreadsheetSheet] }
    | { kind: "pdf"; blob: Blob }
    | { kind: "spreadsheet"; sheets: SpreadsheetSheet[] }
    | { kind: "docx"; buffer: ArrayBuffer }
    | { kind: "deck"; deck: PptxDeck }
    | { kind: "image" | "unsupported" | "unavailable" | "notReady" }
    | { kind: "tooLarge"; limitMB: number }
  );

type BodyFormat = Extract<
  FilePreviewFormat,
  { kind: "code" | "markdown" | "csv" | "pdf" }
>;

function isPreviewError(error: unknown, code: string): boolean {
  return error instanceof FetchError && error.info?.error_code === code;
}

/**
 * The PDF that the server makes of a Word or PowerPoint file. `stored`: the
 * stored PDF only, else `notReady`. `auto`: the stored PDF, else the server
 * converts the file first. `convert`: the server converts the file now.
 */
async function loadOfficePdf(
  fileId: string,
  identity: ChatFileIdentity,
  mode: "stored" | "auto" | "convert",
  signal?: AbortSignal
): Promise<ChatFilePreviewData> {
  try {
    let response: Response;
    if (mode === "convert") {
      response = await fetchChatFile(fileId, "convertPdf", signal);
    } else {
      try {
        response = await fetchChatFile(fileId, "pdf", signal);
      } catch (error) {
        if (!isPreviewError(error, PREVIEW_NOT_READY_ERROR_CODE)) throw error;
        if (mode === "stored") return { ...identity, kind: "notReady" };
        response = await fetchChatFile(fileId, "convertPdf", signal);
      }
    }
    return await readBody(
      response,
      identity,
      { kind: "pdf" },
      PREVIEW_BYTE_LIMITS.pdf
    );
  } catch (error) {
    if (isPreviewError(error, PREVIEW_UNAVAILABLE_ERROR_CODE))
      return { ...identity, kind: "unavailable" };
    throw error;
  }
}

/**
 * An Office file in a form the browser renders: a Word file's own bytes or a
 * .pptx deck's slides. Null when the file loads as a PDF instead.
 */
async function loadOfficeInBrowser(
  fileId: string,
  identity: ChatFileIdentity,
  signal?: AbortSignal
): Promise<ChatFilePreviewData | null> {
  try {
    if (BROWSER_DECK_NAME.test(identity.name)) {
      const deck = await loadDeck(fileId, signal);
      return deck.slides.length > 0
        ? { ...identity, kind: "deck", deck }
        : null;
    }
    if (!BROWSER_DOCX_NAME.test(identity.name)) return null;
    const response = await fetchChatFile(fileId, "original", signal);
    const bytes = await readBoundedBytes(response, MAX_BROWSER_DOCX_BYTES);
    if (!bytes) return null;
    return { ...identity, kind: "docx", buffer: bytes.buffer };
  } catch (error) {
    // A failed read falls back to the PDF; a closed preview stops.
    if (signal?.aborted) throw error;
    return null;
  }
}

/**
 * Loads the preview that the server makes of a file: a spreadsheet's parsed
 * sheets, or a Word or PowerPoint file as a PDF (or in a form the browser
 * renders, with `office: "browser"`).
 */
async function loadServerPreview(
  fileId: string,
  kind: "spreadsheet" | "office",
  identity: ChatFileIdentity,
  options: ChatFilePreviewOptions,
  signal?: AbortSignal
): Promise<ChatFilePreviewData> {
  if (kind === "spreadsheet") {
    const response = await fetchChatFile(fileId, "parsed", signal);
    const preview = parseSpreadsheetPreview(await response.text());
    if (!preview) throw new Error("The spreadsheet preview is malformed");
    return { ...identity, kind: "spreadsheet", sheets: preview.sheets };
  }
  if (options.office === "browser") {
    const inBrowser = await loadOfficeInBrowser(fileId, identity, signal);
    if (inBrowser) return inBrowser;
  }
  return loadOfficePdf(
    fileId,
    identity,
    options.autoConvert === false ? "stored" : "auto",
    signal
  );
}

function identityOfName(displayName: string): ChatFileIdentity {
  return {
    name: displayName,
    mimeType: mime.getType(displayName) ?? "application/octet-stream",
  };
}

/**
 * Asks the server to convert a Word or PowerPoint file to a PDF now, which
 * starts a sandbox, and loads the PDF. For a host that loaded `notReady`.
 */
export function convertChatFilePreview(
  fileId: string,
  displayName: string,
  signal?: AbortSignal
): Promise<ChatFilePreviewData> {
  return loadOfficePdf(fileId, identityOfName(displayName), "convert", signal);
}

/**
 * Reads a preview's body up to `maxBytes`; the server streams files without
 * a length, so the limit applies while reading.
 */
async function readBody(
  response: Response,
  identity: ChatFileIdentity,
  format: BodyFormat,
  maxBytes: number
): Promise<ChatFilePreviewData> {
  const body = await readBoundedResponseChunks(response, maxBytes);
  if (body.kind === "tooLarge")
    return { ...identity, kind: "tooLarge", limitMB: maxBytes / MB };
  const { chunks, size } =
    body.kind === "chunks" ? body : { chunks: [], size: 0 };
  // PDF.js takes ownership of an ArrayBuffer it is given, so a PDF stays a
  // Blob, built from the chunks without a joined copy
  if (format.kind === "pdf")
    return {
      ...identity,
      kind: "pdf",
      blob: new Blob(chunks, { type: "application/pdf" }),
    };
  const bytes = joinChunks(chunks, size);
  return textPreview(identity, format, new TextDecoder().decode(bytes), size);
}

function textPreview(
  identity: ChatFileIdentity,
  format: Extract<FilePreviewFormat, { kind: "code" | "markdown" | "csv" }>,
  text: string,
  size: number
): ChatFilePreviewData {
  switch (format.kind) {
    case "code":
      return {
        ...identity,
        kind: "code",
        language: format.language,
        render: format.render,
        text,
        size,
        lineCount: text.split("\n").length,
      };
    case "markdown":
      return { ...identity, kind: "markdown", text, size };
    case "csv":
      return {
        ...identity,
        kind: "csv",
        sheets: [{ name: identity.name, csv: text, truncated: false }],
      };
  }
}

/**
 * The preview of text that is not stored yet, such as a document that the
 * model writes. A name of another format previews as plain text.
 */
export function textFilePreview(
  name: string,
  text: string
): ChatFilePreviewData {
  const mimeType = mime.getType(name) ?? "text/plain";
  const named = resolveFilePreviewFormat(name, mimeType);
  const format =
    named.kind === "code" || named.kind === "markdown" || named.kind === "csv"
      ? named
      : ({ kind: "code", language: "plaintext" } as const);
  return textPreview(
    { name, mimeType },
    format,
    text,
    new TextEncoder().encode(text).length
  );
}

/**
 * Reads `/api/chat/file/{id}` for a preview: the response names the file and
 * its type, which pick the preview. A spreadsheet previews from the server's
 * parsed sheets, and a Word or PowerPoint file from the PDF the server
 * converts it to; a name in one of these formats skips the original's
 * download. An image or an unsupported file reads no body. `signal` stops
 * the download when the preview closes. `options` picks how a Word or
 * PowerPoint file loads.
 */
export async function loadChatFilePreview(
  fileId: string,
  displayName: string,
  signal?: AbortSignal,
  options: ChatFilePreviewOptions = {}
): Promise<ChatFilePreviewData> {
  const named = resolveFilePreviewFormat(
    displayName,
    "application/octet-stream"
  );
  if (named.kind === "spreadsheet" || named.kind === "office") {
    return loadServerPreview(
      fileId,
      named.kind,
      identityOfName(displayName),
      options,
      signal
    );
  }

  const response = await fetchChatFile(fileId, "original", signal);
  const storedName =
    parseContentDispositionFileName(
      response.headers.get("Content-Disposition")
    ) ?? displayName;
  const contentType =
    response.headers.get("Content-Type") || "application/octet-stream";
  const mimeType =
    contentType === "application/octet-stream"
      ? (mime.getType(storedName) ?? contentType)
      : contentType;
  const identity: ChatFileIdentity = {
    name: withMimeTypeExtension(storedName, mimeType),
    mimeType,
  };
  const format = resolveFilePreviewFormat(identity.name, mimeType);

  switch (format.kind) {
    case "spreadsheet":
    case "office":
      await response.body?.cancel();
      return loadServerPreview(fileId, format.kind, identity, options, signal);
    case "image":
    case "unsupported":
      await response.body?.cancel();
      return { ...identity, kind: format.kind };
    default:
      return readBody(
        response,
        identity,
        format,
        format.kind === "pdf"
          ? PREVIEW_BYTE_LIMITS.pdf
          : PREVIEW_BYTE_LIMITS.text
      );
  }
}
