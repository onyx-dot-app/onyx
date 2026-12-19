import mime from "mime";
import { joinChunks, readBoundedResponseChunks } from "@/lib/fetchUtils";
import { fetchChatFile } from "@/lib/chat/svc";
import { FetchError } from "@/lib/fetcher";
import { parseSpreadsheetPreview } from "@/lib/csv";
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
export const PREVIEW_BYTE_LIMITS = {
  text: 5 * MB,
  pdf: 100 * MB,
};

// The server cannot make a PDF of a Word or PowerPoint file
export const PREVIEW_UNAVAILABLE_ERROR_CODE = "PREVIEW_UNAVAILABLE";
export const PREVIEW_NOT_READY_ERROR_CODE = "PREVIEW_NOT_READY";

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
    | { kind: "image" | "unsupported" | "unavailable" }
    | { kind: "tooLarge"; limitMB: number }
  );

type BodyFormat = Extract<
  FilePreviewFormat,
  { kind: "code" | "markdown" | "csv" | "pdf" }
>;

/**
 * Loads the preview that the server makes of a file: a spreadsheet's parsed
 * sheets, or a Word or PowerPoint file as a PDF. The stored PDF loads when
 * there is one; otherwise the server converts the file first.
 */
async function loadServerPreview(
  fileId: string,
  kind: "spreadsheet" | "office",
  identity: ChatFileIdentity,
  signal?: AbortSignal
): Promise<ChatFilePreviewData> {
  if (kind === "spreadsheet") {
    const response = await fetchChatFile(fileId, "parsed", signal);
    const preview = parseSpreadsheetPreview(await response.text());
    if (!preview) throw new Error("The spreadsheet preview is malformed");
    return { ...identity, kind: "spreadsheet", sheets: preview.sheets };
  }
  try {
    const response = await fetchChatFile(fileId, "pdf", signal).catch(
      (error: unknown) => {
        if (
          error instanceof FetchError &&
          error.info?.error_code === PREVIEW_NOT_READY_ERROR_CODE
        )
          return fetchChatFile(fileId, "convertPdf", signal);
        throw error;
      }
    );
    return await readBody(
      response,
      identity,
      { kind: "pdf" },
      PREVIEW_BYTE_LIMITS.pdf
    );
  } catch (error) {
    if (
      error instanceof FetchError &&
      error.info?.error_code === PREVIEW_UNAVAILABLE_ERROR_CODE
    )
      return { ...identity, kind: "unavailable" };
    throw error;
  }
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
 * the download when the preview closes.
 */
export async function loadChatFilePreview(
  fileId: string,
  displayName: string,
  signal?: AbortSignal
): Promise<ChatFilePreviewData> {
  const named = resolveFilePreviewFormat(
    displayName,
    "application/octet-stream"
  );
  if (named.kind === "spreadsheet" || named.kind === "office") {
    return loadServerPreview(
      fileId,
      named.kind,
      {
        name: displayName,
        mimeType: mime.getType(displayName) ?? "application/octet-stream",
      },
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
      return loadServerPreview(fileId, format.kind, identity, signal);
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
