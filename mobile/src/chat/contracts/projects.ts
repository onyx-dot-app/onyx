import type { ChatFileType } from "@/chat/interfaces";
import type { ChatSessionSummary } from "@/api/chat/sessions";

export enum UserFileStatus {
  UPLOADING = "UPLOADING",
  PROCESSING = "PROCESSING",
  INDEXING = "INDEXING",
  COMPLETED = "COMPLETED",
  SKIPPED = "SKIPPED",
  FAILED = "FAILED",
  CANCELED = "CANCELED",
  DELETING = "DELETING",
}

export interface ProjectFile {
  id: string;
  name: string;
  file_id: string;
  status: UserFileStatus;
  chat_file_type: ChatFileType;
  token_count: number | null;
  created_at: string;
  temp_id?: string | null;
}

export interface RejectedFile {
  file_name: string;
  reason: string;
}

export interface CategorizedFiles {
  user_files: ProjectFile[];
  rejected_files: RejectedFile[];
}

export function isProcessingStatus(status: UserFileStatus | string): boolean {
  const upper = String(status).toUpperCase();
  return (
    upper === UserFileStatus.UPLOADING ||
    upper === UserFileStatus.PROCESSING ||
    upper === UserFileStatus.INDEXING
  );
}

export function isUploadingStatus(status: UserFileStatus | string): boolean {
  return String(status).toUpperCase() === UserFileStatus.UPLOADING;
}

export function isServerProcessingStatus(
  status: UserFileStatus | string,
): boolean {
  const upper = String(status).toUpperCase();
  return (
    upper === UserFileStatus.PROCESSING || upper === UserFileStatus.INDEXING
  );
}

export interface Project {
  id: number;
  name: string;
  description: string | null;
  created_at: string;
  instructions: string | null;
  chat_sessions: ChatSessionSummary[];
}

export interface ProjectDetails {
  project: Project;
  files: ProjectFile[] | null;
  persona_id_to_is_featured: Record<number, boolean> | null;
}
