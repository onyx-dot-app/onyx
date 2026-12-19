import { type APIRequestContext, expect } from "@playwright/test";

/** Deletes a Library file or folder for good, with everything inside it. */
export async function deleteLibraryItem(
  request: APIRequestContext,
  kind: "file" | "folder",
  id: string
): Promise<void> {
  const deleted = await request.post("/api/library/delete", {
    data: { items: [{ kind, id }] },
  });
  expect(deleted.ok(), await deleted.text()).toBeTruthy();
}

export async function deleteLibraryFolder(
  request: APIRequestContext,
  folderId: string
): Promise<void> {
  await deleteLibraryItem(request, "folder", folderId);
}

/** The viewer's My files root id; the call makes My files when it is missing. */
export async function getMyFilesRootId(
  request: APIRequestContext
): Promise<string> {
  const res = await request.post("/api/library/drives");
  expect(res.ok(), await res.text()).toBeTruthy();
  const drives: { id: string }[] = await res.json();
  const root = drives[0];
  if (!root) throw new Error("The user has no My files root");
  return root.id;
}

export async function createLibraryFolder(
  request: APIRequestContext,
  parentId: string,
  name: string
): Promise<string> {
  const res = await request.post("/api/library/folders", {
    data: { parent_id: parentId, name },
  });
  expect(res.ok(), await res.text()).toBeTruthy();
  const folder: { id: string } = await res.json();
  return folder.id;
}

/** Uploads a text file into `folderId` and returns its id. */
export async function uploadLibraryTextFile(
  request: APIRequestContext,
  folderId: string,
  name: string,
  text: string = `Contents of ${name}\n`
): Promise<string> {
  const res = await request.post("/api/library/files", {
    multipart: {
      folder_id: folderId,
      on_conflict: "keep_both",
      file: { name, mimeType: "text/plain", buffer: Buffer.from(text) },
    },
  });
  expect(res.ok(), await res.text()).toBeTruthy();
  const outcome: { status: string; file?: { id: string } } = await res.json();
  expect(outcome.status).toBe("uploaded");
  if (!outcome.file) throw new Error("The upload returned no file");
  return outcome.file.id;
}

/** Uploads `text` as a new version of the file and returns its number. */
export async function uploadLibraryTextVersion(
  request: APIRequestContext,
  fileId: string,
  name: string,
  text: string,
  expectedVersion: number
): Promise<number> {
  const res = await request.post(`/api/library/files/${fileId}/versions`, {
    multipart: {
      expected_version: String(expectedVersion),
      file: { name, mimeType: "text/plain", buffer: Buffer.from(text) },
    },
  });
  expect(res.ok(), await res.text()).toBeTruthy();
  const outcome: { status: string; file?: { newest_version: number } } =
    await res.json();
  expect(outcome.status).toBe("uploaded");
  if (!outcome.file) throw new Error("The upload returned no file");
  return outcome.file.newest_version;
}

/** The user id of the session of `request`. */
export async function getCurrentUserId(
  request: APIRequestContext
): Promise<string> {
  const res = await request.get("/api/me");
  expect(res.ok(), await res.text()).toBeTruthy();
  const me: { id: string } = await res.json();
  return me.id;
}
