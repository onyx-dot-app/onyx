import { fetchChatFile } from "@/lib/chat/svc";
import { parseCsv, parseSpreadsheetPreview } from "@/lib/csv";
import { readBoundedBytes } from "@/lib/fetchUtils";
import { resolveFilePreviewFormat } from "@/lib/filePreview/format";

const KB = 1024;
const MB = 1024 * KB;

/** The most a card hero reads of each kind of file. */
export const FILE_HERO_LIMITS = {
  // Text, markdown and CSV read only this much of the file's start
  textPrefixBytes: 64 * KB,
  // The server's parsed sheets of a workbook
  parsedSheetBytes: 1 * MB,
  // A PDF or Word file draws its first page from the whole file
  documentBytes: 4 * MB,
  sheetRows: 9,
  sheetColumns: 6,
  textLines: 24,
  markdownCharacters: 2000,
};

/** Which hero a file can show, from its name and type alone. */
export type FileHeroSource =
  | "thumbnail"
  | "image"
  | "sheet"
  | "spreadsheet"
  | "text"
  | "markdown"
  | "pdf"
  | "docx"
  | "none";

/** The family a file's type hero is tinted for. */
export type FileHeroFamily =
  | "doc"
  | "sheet"
  | "slides"
  | "pdf"
  | "code"
  | "image"
  | "other";

/** What a card draws: the start of a file. */
export type FileHeroData =
  | { kind: "sheet"; rows: string[][] }
  | { kind: "text"; text: string }
  | { kind: "markdown"; text: string }
  | { kind: "svg"; text: string }
  | { kind: "pdf"; blob: Blob }
  | { kind: "docx"; buffer: ArrayBuffer };

export interface FileHeroFile {
  name: string;
  mimeType: string | null;
  /** The newest version's stored file. */
  fileId: string;
  thumbnailFileId: string | null;
  size: number | null;
}

/** The lower-case extension of a name, without its dot; "" when none. */
export function fileExtension(name: string): string {
  const dot = name.lastIndexOf(".");
  return dot <= 0 ? "" : name.slice(dot + 1).toLowerCase();
}

/** The family that tints a file's type hero. */
export function fileHeroFamily(
  file: Pick<FileHeroFile, "name" | "mimeType">
): FileHeroFamily {
  const extension = fileExtension(file.name);
  const mime = file.mimeType ?? "";
  if (/^(pptx?|key|odp)$/.test(extension)) return "slides";
  if (/^(csv|tsv|xlsx?|xlsm|ods)$/.test(extension)) return "sheet";
  if (extension === "pdf" || mime === "application/pdf") return "pdf";
  if (/^(docx?|odt|rtf|txt|md|markdown|mdx)$/.test(extension)) return "doc";
  if (mime.startsWith("image/") || extension === "svg") return "image";
  const format = resolveFilePreviewFormat(file.name, mime);
  if (format.kind === "code") return "code";
  return "other";
}

function previewFormatOf(file: FileHeroFile) {
  return resolveFilePreviewFormat(
    file.name,
    file.mimeType ?? "application/octet-stream"
  );
}

/** An SVG by its name or its type. */
function isSvg(file: FileHeroFile): boolean {
  const format = previewFormatOf(file);
  return format.kind === "code" && format.render === "svg";
}

/** Which hero a file shows, before anything loads. */
export function fileHeroSource(file: FileHeroFile): FileHeroSource {
  if (file.thumbnailFileId) return "thumbnail";
  const format = previewFormatOf(file);
  const withinDocumentLimit =
    file.size !== null && file.size <= FILE_HERO_LIMITS.documentBytes;
  switch (format.kind) {
    case "image":
      return "image";
    case "csv":
      return "sheet";
    case "spreadsheet":
      return "spreadsheet";
    case "markdown":
      return "markdown";
    case "code":
      return format.render === "svg" ? "image" : "text";
    case "pdf":
      return withinDocumentLimit ? "pdf" : "none";
    case "office":
      // A deck has no renderer in the browser; its type hero shows
      return fileExtension(file.name) === "docx" && withinDocumentLimit
        ? "docx"
        : "none";
    case "unsupported":
      return "none";
  }
}

interface TextPrefix {
  text: string;
  /** The response has more than the text holds. */
  cut: boolean;
}

/** The first `maxBytes` of a response, decoded; the rest is not read. */
async function readTextPrefix(
  response: Response,
  maxBytes: number
): Promise<TextPrefix> {
  const reader = response.body?.getReader();
  // A response without a stream reads whole
  if (!reader) {
    const whole = await response.text();
    return { text: whole.slice(0, maxBytes), cut: whole.length > maxBytes };
  }
  const decoder = new TextDecoder();
  let text = "";
  let size = 0;
  let cut = false;
  try {
    while (!cut) {
      const { done, value } = await reader.read();
      if (done) break;
      const chunk = value.subarray(0, maxBytes - size);
      cut = chunk.byteLength < value.byteLength;
      size += chunk.byteLength;
      text += decoder.decode(chunk, { stream: true });
    }
    await reader.cancel();
  } finally {
    reader.releaseLock();
  }
  return { text: text + decoder.decode(), cut };
}

/** The first rows and columns of a CSV, without a row the read cut short. */
function sheetRows(csv: string, cut: boolean): string[][] {
  const { rows } = parseCsv(csv, {
    maxRows: FILE_HERO_LIMITS.sheetRows + 1,
    maxColumns: FILE_HERO_LIMITS.sheetColumns,
    cut,
  });
  const whole = cut && rows.length > 1 ? rows.slice(0, -1) : rows;
  return whole
    .slice(0, FILE_HERO_LIMITS.sheetRows)
    .filter((row) => row.some((cell) => cell.trim() !== ""));
}

/**
 * Loads what a file's card hero draws, or null for its type hero. It never
 * asks the server to convert a file.
 */
export async function loadFileHero(
  file: FileHeroFile,
  signal?: AbortSignal
): Promise<FileHeroData | null> {
  const source = fileHeroSource(file);
  switch (source) {
    case "sheet": {
      const response = await fetchChatFile(file.fileId, "original", signal);
      const { text, cut } = await readTextPrefix(
        response,
        FILE_HERO_LIMITS.textPrefixBytes
      );
      const rows = sheetRows(text, cut);
      return rows.length ? { kind: "sheet", rows } : null;
    }
    case "spreadsheet": {
      const response = await fetchChatFile(file.fileId, "parsed", signal);
      const body = await readBoundedBytes(
        response,
        FILE_HERO_LIMITS.parsedSheetBytes
      );
      if (!body) return null;
      const first = parseSpreadsheetPreview(new TextDecoder().decode(body))
        ?.sheets[0];
      if (!first) return null;
      const rows = sheetRows(first.csv, false);
      return rows.length ? { kind: "sheet", rows } : null;
    }
    case "text":
    case "markdown":
    case "image": {
      // A raster image draws from its URL; only an SVG's text loads
      if (source === "image" && !isSvg(file)) return null;
      const response = await fetchChatFile(file.fileId, "original", signal);
      const { text } = await readTextPrefix(
        response,
        FILE_HERO_LIMITS.textPrefixBytes
      );
      if (source === "image") return { kind: "svg", text };
      if (!text.trim()) return null;
      if (source === "markdown")
        return {
          kind: "markdown",
          text: text.slice(0, FILE_HERO_LIMITS.markdownCharacters),
        };
      return {
        kind: "text",
        text: text.split("\n").slice(0, FILE_HERO_LIMITS.textLines).join("\n"),
      };
    }
    case "pdf": {
      const response = await fetchChatFile(file.fileId, "original", signal);
      const bytes = await readBoundedBytes(
        response,
        FILE_HERO_LIMITS.documentBytes
      );
      return bytes
        ? { kind: "pdf", blob: new Blob([bytes], { type: "application/pdf" }) }
        : null;
    }
    case "docx": {
      const response = await fetchChatFile(file.fileId, "original", signal);
      const bytes = await readBoundedBytes(
        response,
        FILE_HERO_LIMITS.documentBytes
      );
      return bytes ? { kind: "docx", buffer: bytes.buffer } : null;
    }
    case "thumbnail":
    case "none":
      return null;
  }
}
