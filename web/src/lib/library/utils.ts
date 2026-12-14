import type { IconFunctionComponent } from "@opal/types";
import {
  SvgBubbleText,
  SvgClock,
  SvgDocFile,
  SvgImage,
  SvgSlidesFile,
  SvgSpreadsheetFile,
  SvgUploadCloud,
} from "@opal/icons";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { routeWithQuery } from "@/lib/routes";

export const LIBRARY_PATH = "/app/library";

export type LibrarySort = "recent" | "name";

export function libraryFolderHref(
  folderId: string
): `/app/library/folders/${string}` {
  return `/app/library/folders/${folderId}`;
}

/** A Library file, open in the panel of a new chat. */
export function libraryFileHref(
  fileId: string,
  version?: number | null
): `/app?${string}` {
  return routeWithQuery("/app", {
    [SEARCH_PARAM_NAMES.LIBRARY_FILE]: fileId,
    [SEARCH_PARAM_NAMES.LIBRARY_VERSION]: version ?? undefined,
  });
}

/** `/api/library/recent`'s `source` and `category` filters. */
export interface LibraryFileFilters {
  source?: "CHAT" | "UPLOAD";
  category?: "report" | "sheet" | "slides" | "image";
}

/** The views in the sidebar's order. */
export const LIBRARY_FILE_VIEWS = [
  "recent",
  "chats",
  "uploads",
  "docs",
  "sheets",
  "slides",
  "images",
] as const;

export type LibraryFileView = (typeof LIBRARY_FILE_VIEWS)[number];

export const LIBRARY_VIEWS: Record<
  LibraryFileView,
  { icon: IconFunctionComponent; filters: LibraryFileFilters }
> = {
  recent: { icon: SvgClock, filters: {} },
  chats: { icon: SvgBubbleText, filters: { source: "CHAT" } },
  uploads: { icon: SvgUploadCloud, filters: { source: "UPLOAD" } },
  docs: { icon: SvgDocFile, filters: { category: "report" } },
  sheets: { icon: SvgSpreadsheetFile, filters: { category: "sheet" } },
  slides: { icon: SvgSlidesFile, filters: { category: "slides" } },
  images: { icon: SvgImage, filters: { category: "image" } },
};

export function isLibraryFileView(value: string): value is LibraryFileView {
  return LIBRARY_FILE_VIEWS.some((view) => view === value);
}

export const LIBRARY_STARTERS = ["doc", "slides", "sheet"] as const;

/** Each starter's icon and Onyx theme colour: a pale fill, and the strong
 * shade for the icon. */
export const STARTER_STYLES = {
  doc: {
    icon: SvgDocFile,
    fill: "bg-theme-blue-01",
    stroke: "stroke-theme-blue-05",
  },
  slides: {
    icon: SvgSlidesFile,
    fill: "bg-theme-orange-01",
    stroke: "stroke-theme-orange-05",
  },
  sheet: {
    icon: SvgSpreadsheetFile,
    fill: "bg-theme-green-01",
    stroke: "stroke-theme-green-05",
  },
} satisfies Record<
  (typeof LIBRARY_STARTERS)[number],
  { icon: IconFunctionComponent; fill: string; stroke: string }
>;

/** What a Library card calls a file, from its name. */
export type LibraryFileKind =
  | "doc"
  | "slides"
  | "sheet"
  | "pdf"
  | "image"
  | "code"
  | "file";

const KIND_PATTERNS: [LibraryFileKind, RegExp][] = [
  ["slides", /\.(pptx?|key|odp)$/i],
  ["sheet", /\.(xlsx?|xlsm|xlsb|ods|csv|tsv|numbers)$/i],
  ["pdf", /\.pdf$/i],
  ["image", /\.(png|jpe?g|gif|webp|svg|bmp|avif)$/i],
  ["doc", /\.(md|markdown|txt|docx?|odt|rtf|pages)$/i],
  [
    "code",
    /\.(py|ts|tsx|js|jsx|json|ya?ml|toml|html?|sh|sql|go|rs|java|c|cpp|h|rb|css)$/i,
  ],
];

export function libraryFileKind(name: string): LibraryFileKind {
  return KIND_PATTERNS.find(([, pattern]) => pattern.test(name))?.[0] ?? "file";
}
