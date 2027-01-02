import type { FileDescriptor } from "@/app/app/types";
import { type ProjectFile, UserFileStatus } from "@/lib/projects/types";

export function projectsFileToFileDescriptor(
  file: ProjectFile
): FileDescriptor {
  return {
    id: file.file_id,
    type: file.chat_file_type,
    name: file.name,
    user_file_id: file.id,
  };
}

/** A sent message's file as a composer attachment. */
export function fileDescriptorToProjectFile(file: FileDescriptor): ProjectFile {
  return {
    id: file.user_file_id ?? file.id,
    file_id: file.id,
    name: file.name ?? "",
    project_id: null,
    user_id: null,
    created_at: "",
    status: UserFileStatus.COMPLETED,
    file_type: "",
    last_accessed_at: "",
    chat_file_type: file.type,
    token_count: null,
    chunk_count: null,
  };
}

/** The files a retry of a sent message sends: its own, then the composer's. */
export function resendFiles(
  sent: { files?: FileDescriptor[] },
  composerFiles: ProjectFile[]
): ProjectFile[] {
  const sentFiles = (sent.files ?? []).map(fileDescriptorToProjectFile);
  const sentIds = new Set(sentFiles.map((file) => file.id));
  return [
    ...sentFiles,
    ...composerFiles.filter((file) => !sentIds.has(file.id)),
  ];
}

/** True while a file is uploading or still being processed for use in chat. */
export function isFilePending(status: UserFileStatus): boolean {
  return (
    status === UserFileStatus.UPLOADING ||
    status === UserFileStatus.PROCESSING ||
    status === UserFileStatus.INDEXING
  );
}

const FAST_POLL_MS = 1_000;
const NORMAL_POLL_MS = 3_000;
const SLOW_POLL_MS = 5_000;

/**
 * The wait before the next status request, from the time since the newest file
 * was added. Most files are ready within seconds, and Send stays blocked until
 * then. The normal phase asks at 9, 12, ... 21 s. The slow phase makes up for
 * the extra requests of the fast phase.
 */
export function fileStatusPollDelayMs(elapsedMs: number): number {
  if (elapsedMs < 6_000) return FAST_POLL_MS;
  if (elapsedMs < 21_000) return NORMAL_POLL_MS;
  return SLOW_POLL_MS;
}
