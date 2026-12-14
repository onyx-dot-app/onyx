import type {
  CreateLibraryFolderRequest,
  LibraryItemReference,
  LibraryItemsRequest,
  RestoreLibraryVersionRequest,
  UpdateLibraryFileRequest,
  UpdateLibraryFolderRequest,
} from "@onyx-ai/shared/api";
import { parseErrorDetail } from "@/lib/fetcher";

async function request(
  path: string,
  method: "POST" | "PATCH",
  body:
    | CreateLibraryFolderRequest
    | UpdateLibraryFileRequest
    | UpdateLibraryFolderRequest
    | RestoreLibraryVersionRequest
    | LibraryItemsRequest
    | FormData
): Promise<void> {
  const json = !(body instanceof FormData);
  const res = await fetch(`/api/library/${path}`, {
    method,
    headers: json ? { "Content-Type": "application/json" } : undefined,
    body: json ? JSON.stringify(body) : body,
  });
  if (!res.ok)
    throw new Error(
      await parseErrorDetail(res, `Request failed (${res.status})`)
    );
}

export function createFolder(parentId: string, name: string): Promise<void> {
  return request("folders", "POST", { parent_id: parentId, name });
}

export function updateItem(
  { kind, id }: LibraryItemReference,
  patch: UpdateLibraryFileRequest & UpdateLibraryFolderRequest
): Promise<void> {
  return request(`${kind}s/${id}`, "PATCH", patch);
}

/** Copies `version` as the newest version. `expectedVersion` is the newest
 * version the page showed: a newer one saved meanwhile fails with 409. */
export function restoreVersion(
  fileId: string,
  version: number,
  expectedVersion: number
): Promise<void> {
  return request(`files/${fileId}/versions/${version}/restore`, "POST", {
    expected_version: expectedVersion,
  });
}

/** Uploads `file` as a new file in `folderId`, by default My Library. A
 * name the folder has already gets a free one, such as "name (2)". */
export function uploadFile(file: File, folderId: string | null): Promise<void> {
  const form = new FormData();
  form.append("file", file);
  if (folderId) form.append("folder_id", folderId);
  return request("files", "POST", form);
}

export function deleteItems(items: LibraryItemReference[]): Promise<void> {
  return request("delete", "POST", { items });
}
