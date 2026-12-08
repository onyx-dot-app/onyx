// The /api/library response shapes, as the backend's library API returns them.

/** A folder on a path: the root (My Library) first. */
export interface LibraryCrumb {
  id: string;
  name: string;
}

export interface LibraryFolder {
  id: string;
  // The root's stored name is "My Library"; the page translates it
  name: string;
  // Null only on the root
  parent_id: string | null;
  searchable: boolean;
  is_root: boolean;
  created_at: string;
  updated_at: string;
  trashed_at: string | null;
}

export interface LibraryFile {
  // The library file id; /app/artifacts/<id> links use it too
  id: string;
  name: string;
  folder_id: string;
  // Of the newest version
  mime_type: string | null;
  size: number | null;
  updated_at: string;
  // The newest version's number, from 1
  version: number;
  // The newest version's bytes, from /api/chat/file/{file_id}
  file_id: string;
  // A JPEG of the first page of a PDF, deck or Word file
  thumbnail_file_id: string | null;
  // The chat that made the file; null for an upload or once that chat is
  // deleted
  chat_id: string | null;
  // The user uploaded it: it gets no new version
  uploaded: boolean;
  searchable: boolean;
  trashed_at: string | null;
}

export interface LibraryRoot {
  folder: LibraryFolder;
  folder_count: number;
  file_count: number;
}

export interface LibraryFolderContents {
  folder: LibraryFolder;
  // Root first, this folder last
  breadcrumb: LibraryCrumb[];
  // In the page's sort (newest change first, or by name)
  folders: LibraryFolder[];
  // In the page's sort, after every folder
  files: LibraryFile[];
  // Null: no more items
  next_cursor: string | null;
}

export type LibrarySort = "recent" | "name";

export interface LibraryFilePage {
  items: LibraryFile[];
  next_cursor: string | null;
}

export interface LibraryVersion {
  version: number;
  file_id: string;
  title: string | null;
  // Why the version was made, such as "Restored v2"
  version_reason: string | null;
  mime_type: string | null;
  size: number | null;
  thumbnail_file_id: string | null;
  // The chat that wrote this version; null for a restore by a person
  chat_id: string | null;
  created_at: string;
}

export interface LibraryFileDetail {
  file: LibraryFile;
  // The folders that hold the file, root first
  breadcrumb: LibraryCrumb[];
  // Newest first
  versions: LibraryVersion[];
}

export type LibraryItemKind = "file" | "folder";

export interface LibraryItemRef {
  kind: LibraryItemKind;
  id: string;
}

export interface LibraryRestoredItem extends LibraryItemRef {
  // The name it came back under: " (n)" when a live item took the old one
  name: string;
}

export interface LibraryRestoreResult {
  // In request order
  items: LibraryRestoredItem[];
}

export interface LibraryTrash {
  // Newest trash first; files follow every folder
  folders: LibraryFolder[];
  files: LibraryFile[];
  // Null: no more items
  next_cursor: string | null;
}
