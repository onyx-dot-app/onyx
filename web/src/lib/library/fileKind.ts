import { resolveFilePreviewFormat } from "@/lib/filePreview/format";
import { loadChatFilePreview } from "@/lib/filePreview/loadChatFilePreview";

/** What a Library card calls a file, from its name. */
export type LibraryFileKind =
  | "doc"
  | "slides"
  | "sheet"
  | "webPage"
  | "pdf"
  | "image"
  | "code"
  | "file";

const KIND_PATTERNS: [LibraryFileKind, RegExp][] = [
  ["slides", /\.(pptx?|key|odp)$/i],
  ["sheet", /\.(xlsx?|xlsm|ods|csv|tsv)$/i],
  ["webPage", /\.html?$/i],
  ["pdf", /\.pdf$/i],
  ["image", /\.(png|jpe?g|gif|webp|svg|bmp|avif)$/i],
  ["doc", /\.(md|markdown|txt|docx?|odt|rtf)$/i],
  [
    "code",
    /\.(py|ts|tsx|js|jsx|json|ya?ml|toml|sh|sql|go|rs|java|c|cpp|h|rb|css)$/i,
  ],
];

export function libraryFileKind(name: string): LibraryFileKind {
  return KIND_PATTERNS.find(([, pattern]) => pattern.test(name))?.[0] ?? "file";
}

/** A file whose versions Compare can diff as lines of text. */
export function isComparableFile(name: string, mimeType: string): boolean {
  const format = resolveFilePreviewFormat(name, mimeType);
  return (
    format.kind === "code" ||
    format.kind === "markdown" ||
    format.kind === "csv"
  );
}

/** A version's text, for Compare; null when it is not text. */
export async function loadVersionText(
  fileId: string,
  name: string
): Promise<string | null> {
  const preview = await loadChatFilePreview(fileId, name);
  if (preview.kind === "code" || preview.kind === "markdown")
    return preview.text;
  if (preview.kind === "csv") return preview.sheets[0].csv;
  return null;
}
