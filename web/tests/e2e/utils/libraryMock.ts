import type { Page } from "@playwright/test";
import type {
  LibraryFile,
  LibraryFileDetail,
  LibraryFolder,
  LibraryFolderContents,
  LibraryRoot,
  LibraryTrash,
} from "@/lib/library/types";

const NOW = new Date().toISOString();
const ROOT_ID = "00000000-0000-4000-8000-00000000000a";

export function mockLibraryFolder(
  id: string,
  name: string,
  parentId: string | null = ROOT_ID
): LibraryFolder {
  return {
    id,
    name,
    parent_id: parentId,
    searchable: true,
    is_root: parentId === null,
    created_at: NOW,
    updated_at: NOW,
    trashed_at: null,
  };
}

export const LIBRARY_ROOT = mockLibraryFolder(ROOT_ID, "My Library", null);

export function mockLibraryFile(
  id: string,
  name: string,
  overrides: Partial<LibraryFile> = {}
): LibraryFile {
  return {
    id,
    name,
    folder_id: ROOT_ID,
    mime_type: "text/markdown",
    size: 64,
    updated_at: NOW,
    version: 1,
    file_id: `${id}-v1`,
    thumbnail_file_id: null,
    chat_id: null,
    uploaded: false,
    searchable: true,
    trashed_at: null,
    ...overrides,
  };
}

interface LibraryMock {
  folders?: LibraryFolder[];
  files?: LibraryFile[];
  trash?: LibraryTrash;
  // Each file's text, by its file_id
  texts?: Record<string, string>;
}

/**
 * Serves `/api/library` from the given root contents, and each file's bytes,
 * so the Library renders without the backend's library routes.
 */
export async function mockLibrary(
  page: Page,
  { folders = [], files = [], trash, texts = {} }: LibraryMock
): Promise<void> {
  const root: LibraryRoot = {
    folder: LIBRARY_ROOT,
    folder_count: folders.length,
    file_count: files.length,
  };
  const contents: LibraryFolderContents = {
    folder: LIBRARY_ROOT,
    breadcrumb: [{ id: LIBRARY_ROOT.id, name: LIBRARY_ROOT.name }],
    folders,
    files,
    next_cursor: null,
  };
  await page.route("**/api/library/root", (route) =>
    route.fulfill({ json: root })
  );
  await page.route(`**/api/library/folders/${ROOT_ID}?*`, (route) =>
    route.fulfill({ json: contents })
  );
  for (const folder of folders) {
    const inside: LibraryFolderContents = {
      folder,
      breadcrumb: [
        { id: LIBRARY_ROOT.id, name: LIBRARY_ROOT.name },
        { id: folder.id, name: folder.name },
      ],
      folders: [],
      files: [],
      next_cursor: null,
    };
    await page.route(`**/api/library/folders/${folder.id}?*`, (route) =>
      route.fulfill({ json: inside })
    );
  }
  await page.route("**/api/library/trash", (route) =>
    route.fulfill({
      json: trash ?? { folders: [], files: [], next_cursor: null },
    })
  );
  for (const file of files) {
    const detail: LibraryFileDetail = {
      file,
      breadcrumb: [{ id: LIBRARY_ROOT.id, name: LIBRARY_ROOT.name }],
      versions: [
        {
          version: file.version,
          file_id: file.file_id,
          title: null,
          version_reason: null,
          mime_type: file.mime_type,
          size: file.size,
          thumbnail_file_id: null,
          chat_id: file.chat_id,
          created_at: file.updated_at,
        },
      ],
    };
    await page.route(`**/api/library/files/${file.id}`, (route) =>
      route.fulfill({ json: detail })
    );
    await page.route(`**/api/chat/file/${file.file_id}*`, (route) =>
      route.fulfill({
        contentType: file.mime_type ?? "application/octet-stream",
        headers: {
          "Content-Disposition": `attachment; filename="${file.name}"`,
        },
        body: texts[file.file_id] ?? `# ${file.name}\n`,
      })
    );
  }
}
