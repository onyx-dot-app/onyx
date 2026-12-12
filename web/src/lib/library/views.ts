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

/** A list of the whole Library's files, filtered by `/api/library/recent`'s
 * `source` and `category`. */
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

export function libraryViewHref(
  view: LibraryFileView
): `/app/library/views/${string}` {
  return `/app/library/views/${view}`;
}
