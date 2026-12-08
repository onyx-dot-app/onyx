import { parseErrorDetail } from "@/lib/fetcher";
import type {
  LibraryFile,
  LibraryFileDetail,
  LibraryFolder,
  LibraryItemRef,
  LibraryRestoreResult,
} from "@/lib/library/types";

const BASE = "/api/library";

type RequestBody =
  | { parent_id: string | null; name: string }
  | FolderPatch
  | FilePatch
  | { items: LibraryItemRef[] }
  | { expected_version: number };

export interface FolderPatch {
  name?: string;
  parent_id?: string;
  searchable?: boolean;
}

export interface FilePatch {
  name?: string;
  folder_id?: string;
  searchable?: boolean;
}

async function request<T>(
  url: string,
  method: "POST" | "PATCH" | "DELETE",
  body?: RequestBody
): Promise<T> {
  const res = await fetch(url, {
    method,
    headers:
      body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) {
    throw new Error(
      await parseErrorDetail(res, `Request failed (${res.status})`)
    );
  }
  return res.json();
}

export function createFolder(
  parentId: string,
  name: string
): Promise<LibraryFolder> {
  return request(`${BASE}/folders`, "POST", { parent_id: parentId, name });
}

export function updateFolder(
  folderId: string,
  patch: FolderPatch
): Promise<LibraryFolder> {
  return request(`${BASE}/folders/${folderId}`, "PATCH", patch);
}

export function updateFile(
  fileId: string,
  patch: FilePatch
): Promise<LibraryFile> {
  return request(`${BASE}/files/${fileId}`, "PATCH", patch);
}

/** Copies `version` as the newest version. `expectedVersion` is the newest
 * version the page showed: a newer one saved meanwhile fails with 409. */
export function restoreVersion(
  fileId: string,
  version: number,
  expectedVersion: number
): Promise<LibraryFileDetail> {
  return request(
    `${BASE}/files/${fileId}/versions/${version}/restore`,
    "POST",
    {
      expected_version: expectedVersion,
    }
  );
}

export function moveToTrash(items: LibraryItemRef[]): Promise<void> {
  return request(`${BASE}/trash`, "POST", { items });
}

export function restoreFromTrash(
  items: LibraryItemRef[]
): Promise<LibraryRestoreResult> {
  return request(`${BASE}/trash/restore`, "POST", { items });
}

export function deleteForever(items: LibraryItemRef[]): Promise<void> {
  return request(`${BASE}/trash`, "DELETE", { items });
}
