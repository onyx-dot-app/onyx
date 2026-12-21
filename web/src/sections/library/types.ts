import type { LibraryFileView, LibraryVersionView } from "@/lib/library/types";

export type UploadRowState =
  | { kind: "queued" }
  | { kind: "uploading"; progress: number }
  /**
   * `changed`: a Replace found a newer version than the one the user saw;
   * `newest` is that version, when the server sent it.
   */
  | {
      kind: "asking";
      existing: LibraryFileView;
      changed: boolean;
      newest?: LibraryVersionView | null;
    }
  | { kind: "uploaded"; file: LibraryFileView; replaced: boolean }
  | { kind: "rejected"; reason: string }
  | { kind: "failed"; message: string }
  | { kind: "cancelled" };

/** One file of the upload tray. */
export interface UploadRow {
  id: string;
  name: string;
  /** The files picked or dropped together. */
  batchId: string;
  state: UploadRowState;
}

/** Whether the row's request is over (a clash waits for the user). */
export function isUploadSettled(state: UploadRowState): boolean {
  return state.kind !== "queued" && state.kind !== "uploading";
}

/** Whether the row has not ended: it waits, runs or asks about a clash. */
export function isUploadOpen(state: UploadRowState): boolean {
  return state.kind === "asking" || !isUploadSettled(state);
}

/** The version on screen: the newest one, or the one `?version=N` names. */
export interface ShownVersion {
  version: number;
  fileId: string;
  size: number;
  modifiedAt: string;
}

/** The shown version of a Library file. */
export interface FileSource {
  fileName: string;
  storedFileId: string;
}
