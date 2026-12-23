/**
 * Client wrappers around `backend/onyx/server/features/library/api.py`.
 * Failures throw `FetchError` with the backend reason as the message. The UI
 * shows `fetchErrorDetail(error)` or a translated fallback, not `message`.
 */
import { mutate } from "swr";
import { errorHandlingFetchWith, parseFetcherResponse } from "@/lib/fetcher";
import type {
  CreateFolderRequest,
  DeletedItems,
  ItemsRequest,
  LibraryChild,
  LibraryFileView,
  LibraryFolderView,
  LibraryItemRef,
  MoveRequest,
  OnConflict,
  PatchItemRequest,
  RestoreRequest,
  SaveToLibraryRequest,
  UploadOutcome,
} from "@/lib/library/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import {
  postWithProgress,
  UploadRequestError,
  type UploadProgressOptions,
} from "@/lib/upload/postWithProgress";

const LIBRARY_API = "/api/library";
const FILE_KEY_PREFIX = SWR_KEYS.libraryFile("");
const CHAT_ARTIFACT_KEY_PREFIX = SWR_KEYS.chatArtifact("", null);

type JsonBody =
  | CreateFolderRequest
  | PatchItemRequest
  | MoveRequest
  | ItemsRequest
  | RestoreRequest
  | SaveToLibraryRequest;

function send<T>(
  url: string,
  method: "POST" | "PUT" | "PATCH" | "DELETE",
  body?: JsonBody
): Promise<T> {
  if (body === undefined) return errorHandlingFetchWith<T>(url, { method });
  return errorHandlingFetchWith<T>(url, {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

function itemUrl(ref: LibraryItemRef): string {
  return ref.kind === "file"
    ? `${LIBRARY_API}/files/${ref.id}`
    : `${LIBRARY_API}/folders/${ref.id}`;
}

/** Uploads with progress; a failed response throws the same error as `send`. */
async function upload<T>(
  url: string,
  form: FormData,
  options: UploadProgressOptions
): Promise<T> {
  try {
    return await postWithProgress<T>(url, form, options);
  } catch (error) {
    if (!(error instanceof UploadRequestError)) throw error;
    return parseFetcherResponse<T>(
      new Response(error.responseText, { status: error.status })
    );
  }
}

interface RevalidateLibraryOptions {
  /** Files that are gone: their cached reads are dropped, not read again. */
  goneFileIds?: string[];
  /** Read every cached file again, as a folder rename or move changes
   * the location of the files under it. */
  allFiles?: boolean;
}

/** Whether `key` reads a file record itself, not its versions or feed. */
function isFileRecordKey(key: string): boolean {
  return (
    key.startsWith(FILE_KEY_PREFIX) &&
    !key.slice(FILE_KEY_PREFIX.length).includes("/")
  );
}

/** Whether `key` reads file `fileId` or one of its parts (versions, feed). */
function readsFile(key: string, fileId: string): boolean {
  const fileKey = SWR_KEYS.libraryFile(fileId);
  return (
    key === fileKey ||
    key.startsWith(`${fileKey}/`) ||
    key.startsWith(`${fileKey}?`)
  );
}

/** The artifact that a chat artifact read (`useChatArtifact`) names, or null. */
function chatArtifactIdOf(key: string): string | null {
  if (!key.startsWith(CHAT_ARTIFACT_KEY_PREFIX)) return null;
  return key.slice(CHAT_ARTIFACT_KEY_PREFIX.length).split("?")[0] ?? null;
}

/**
 * Revalidates cached Library reads after a mutation. Of the file reads, only
 * the files in `touchedFileIds` are read again (all of them with
 * `allFiles`): other open files did not change. A chat artifact read
 * carries its Library file (name, size, location), so it is read again for
 * a touched or gone file too.
 */
export async function revalidateLibrary(
  touchedFileIds: string[] = [],
  { goneFileIds = [], allFiles = false }: RevalidateLibraryOptions = {}
): Promise<unknown[]> {
  const isGone = (key: string) => goneFileIds.some((id) => readsFile(key, id));
  if (goneFileIds.length > 0)
    await mutate((key) => typeof key === "string" && isGone(key), undefined, {
      revalidate: false,
    });
  const touchedFileKeys = new Set(
    touchedFileIds.map((id) => SWR_KEYS.libraryFile(id))
  );
  const changedIds = new Set([...touchedFileIds, ...goneFileIds]);
  return mutate((key) => {
    if (typeof key !== "string") return false;
    const artifactId = chatArtifactIdOf(key);
    if (artifactId !== null) return allFiles || changedIds.has(artifactId);
    if (!key.startsWith(SWR_KEYS.libraryPrefix)) return false;
    if (isGone(key)) return false;
    return allFiles || !isFileRecordKey(key) || touchedFileKeys.has(key);
  });
}

/**
 * Makes the viewer's My files when it does not exist and returns the drives.
 * A repeated call changes nothing.
 */
export function createLibraryDrives(): Promise<LibraryFolderView[]> {
  return send(`${LIBRARY_API}/drives`, "POST");
}

/** Records that the viewer opened the file (Recent). */
export async function recordLibraryView(fileId: string): Promise<void> {
  await send<null>(`${LIBRARY_API}/files/${fileId}/view`, "POST");
}

/**
 * Tells the server that the chat's panel shows a Library file, so the
 * chat's next turns name it to the model.
 */
export async function markLibraryFileOpenInChat(
  sessionId: string,
  artifactId: string
): Promise<void> {
  await send<null>(SWR_KEYS.chatLibraryFile(sessionId, artifactId), "PUT");
}

export function createFolder(
  parentId: string,
  name: string
): Promise<LibraryFolderView> {
  return send(`${LIBRARY_API}/folders`, "POST", { parent_id: parentId, name });
}

export function patchItem(
  ref: LibraryItemRef & { kind: "file" },
  patch: PatchItemRequest
): Promise<LibraryFileView>;
export function patchItem(
  ref: LibraryItemRef & { kind: "folder" },
  patch: PatchItemRequest
): Promise<LibraryFolderView>;
export function patchItem(
  ref: LibraryItemRef,
  patch: PatchItemRequest
): Promise<LibraryFolderView | LibraryFileView>;
export function patchItem(
  ref: LibraryItemRef,
  patch: PatchItemRequest
): Promise<LibraryFolderView | LibraryFileView> {
  return send(itemUrl(ref), "PATCH", patch);
}

export function moveItems(
  items: LibraryItemRef[],
  targetFolderId: string
): Promise<LibraryChild[]> {
  return send(`${LIBRARY_API}/move`, "POST", {
    items,
    target_folder_id: targetFolderId,
  });
}

export function uploadLibraryFile(
  folderId: string,
  file: File,
  onConflict: OnConflict,
  options: UploadProgressOptions = {}
): Promise<UploadOutcome> {
  const form = new FormData();
  form.append("folder_id", folderId);
  form.append("file", file);
  form.append("on_conflict", onConflict);
  return upload<UploadOutcome>(`${LIBRARY_API}/files`, form, options);
}

export function uploadNewVersion(
  fileId: string,
  file: File,
  expectedVersion: number,
  options: UploadProgressOptions = {}
): Promise<UploadOutcome> {
  const form = new FormData();
  form.append("file", file);
  form.append("expected_version", String(expectedVersion));
  return upload<UploadOutcome>(
    `${LIBRARY_API}/files/${fileId}/versions`,
    form,
    options
  );
}

export function restoreVersion(
  fileId: string,
  version: number,
  expectedVersion: number
): Promise<LibraryFileView> {
  return send(
    `${LIBRARY_API}/files/${fileId}/versions/${version}/restore`,
    "POST",
    { expected_version: expectedVersion }
  );
}

/**
 * Saves a chat file to the Library: the same file, with its versions, goes
 * into `folderId`, or the top of My files. A file that is in the Library
 * already stays where it is. Gives the file as the Library holds it, with the
 * name that the save gave it.
 */
export function saveToLibrary(
  fileId: string,
  folderId: string | null = null
): Promise<LibraryFileView> {
  return send(`${LIBRARY_API}/files/${fileId}/save`, "POST", {
    folder_id: folderId,
  });
}

/**
 * Deletes the items with everything inside them, for good. Gives the ids of
 * the files that the delete took, also those inside a deleted folder.
 */
export async function deleteLibraryItems(
  items: LibraryItemRef[]
): Promise<string[]> {
  const deleted = await send<DeletedItems>(`${LIBRARY_API}/delete`, "POST", {
    items,
  });
  return deleted.file_ids;
}
