export const LIBRARY_PATH = "/app/library";
export const LIBRARY_TRASH_PATH = "/app/library/trash";

export function libraryFolderHref(
  folderId: string
): `/app/library/folders/${string}` {
  return `/app/library/folders/${folderId}`;
}

export function libraryFileHref(
  fileId: string,
  version?: number | null
): `/app/library/files/${string}` {
  return version
    ? `/app/library/files/${fileId}?version=${version}`
    : `/app/library/files/${fileId}`;
}
