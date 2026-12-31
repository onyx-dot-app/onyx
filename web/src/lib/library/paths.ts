import { isUnder } from "@/lib/routes";
import { isUuid } from "@/lib/uuid";
import type { Route } from "next";
import type {
  LibraryChild,
  LibraryCrumb,
  LibraryFolderView,
  LibraryItemRef,
} from "@/lib/library/types";

/** The Library home: Recent. */
export const LIBRARY_PATH = "/app/library";

/** The root of the viewer's own drive. */
export const LIBRARY_MY_FILES_PATH = "/app/library/my-files";

/** Library folder and file ids are UUIDs. */
export function isLibraryId(value: string): boolean {
  return isUuid(value);
}

export function libraryFolderHref(
  folderId: string
): `/app/library/folders/${string}` {
  return `/app/library/folders/${folderId}`;
}

/** A file's page; `version` opens that version instead of the newest. */
export function libraryFileHref(
  fileId: string,
  version?: number | null
): `/app/library/files/${string}` {
  const base = `/app/library/files/${fileId}` as const;
  return version == null ? base : `${base}?version=${version}`;
}

/** The query value that opens a file page on its Versions tab. */
export const LIBRARY_VERSIONS_TAB = "versions";

/** A file's page, open on the Versions tab. */
export function libraryFileVersionsHref(
  fileId: string
): `/app/library/files/${string}` {
  return `/app/library/files/${fileId}?tab=${LIBRARY_VERSIONS_TAB}`;
}

/** The file or folder a Library page shows, from its path; else null. */
export function parseLibraryItemPath(pathname: string): LibraryItemRef | null {
  const match = /^\/app\/library\/(files|folders)\/([^/]+)\/?$/.exec(pathname);
  const id = match?.[2];
  if (!match || !id || !isLibraryId(id)) return null;
  return { kind: match[1] === "files" ? "file" : "folder", id };
}

/** Whether the path is a Library list or folder page, where the Library tab
 * returns. A path that shows the not-found page is not. */
export function isLibraryListPage(pathname: string): boolean {
  return (
    pathname === LIBRARY_PATH ||
    pathname === LIBRARY_MY_FILES_PATH ||
    parseLibraryItemPath(pathname)?.kind === "folder"
  );
}

/** The `?version=N` of a file page: a positive whole number, or null. */
export function parseLibraryVersion(value: string | null): number | null {
  if (value === null || !/^[1-9][0-9]{0,8}$/.test(value)) return null;
  return Number(value);
}

/** True for a version that a file page opens: none (the newest) or one that
 * `parseLibraryVersion` reads. The page opens the newest for any other. */
export function libraryOpensVersion(version: number | null): boolean {
  return version === null || parseLibraryVersion(String(version)) !== null;
}

/** A Library view in the sidebar; `all` is the home. */
export type LibraryView = "all" | "myFiles";

/** The Library views, in sidebar order, and the page each opens. */
export const LIBRARY_VIEWS: readonly { view: LibraryView; href: Route }[] = [
  { view: "all", href: LIBRARY_PATH },
  { view: "myFiles", href: LIBRARY_MY_FILES_PATH },
];

/** The path to a folder, with the folder last. */
export function folderTrail(folder: LibraryFolderView): LibraryCrumb[] {
  return [
    ...folder.breadcrumb.filter((crumb) => crumb.id !== folder.id),
    { id: folder.id, name: folder.name },
  ];
}

/** The folder that holds the row: the last folder of its location. */
export function libraryRowFolderId(row: LibraryChild): string | undefined {
  return row.location?.at(-1)?.id;
}

/** The view a Library path belongs to. All is the home; folders and files
 * are in My files. */
export function libraryViewOf(pathname: string): LibraryView | null {
  if (pathname === LIBRARY_PATH || pathname === `${LIBRARY_PATH}/`)
    return "all";
  if (isUnder(pathname, LIBRARY_PATH)) return "myFiles";
  return null;
}
