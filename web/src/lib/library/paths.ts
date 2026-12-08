import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { routeWithQuery } from "@/lib/routes";

export const LIBRARY_PATH = "/app/library";
export const LIBRARY_TRASH_PATH = "/app/library/trash";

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
