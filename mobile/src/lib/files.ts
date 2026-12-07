import { UserFileStatus, type ProjectFile } from "@/chat/contracts/projects";
import { ChatFileType } from "@/chat/interfaces";
import type { NormalizedAsset } from "@/api/files/upload";

const IMAGE_EXTENSIONS = ["png", "jpg", "jpeg", "gif", "webp", "heic", "bmp"];

export function extensionOf(name: string): string {
  const dot = name.lastIndexOf(".");
  if (dot <= 0 || dot === name.length - 1) return "";
  return name.slice(dot + 1).toUpperCase();
}

export function isImageName(name: string): boolean {
  return IMAGE_EXTENSIONS.includes(extensionOf(name).toLowerCase());
}

export function isFailedFile(file: ProjectFile): boolean {
  return String(file.status).toUpperCase() === UserFileStatus.FAILED;
}

export function buildOptimisticFile(
  asset: NormalizedAsset,
  tempId: string,
): ProjectFile {
  return {
    id: tempId,
    temp_id: tempId,
    name: asset.name,
    file_id: tempId,
    status: UserFileStatus.UPLOADING,
    chat_file_type: asset.mimeType?.startsWith("image/")
      ? ChatFileType.IMAGE
      : ChatFileType.DOCUMENT,
    token_count: null,
    created_at: new Date().toISOString(),
  };
}

export const DEFAULT_MAX_UPLOAD_MB = 100;

export function resolveMaxUploadMb(maxUploadMb: number | null): number {
  return maxUploadMb != null && maxUploadMb > 0
    ? maxUploadMb
    : DEFAULT_MAX_UPLOAD_MB;
}

export function partitionBySize(
  assets: NormalizedAsset[],
  maxUploadMb: number | null,
): { valid: NormalizedAsset[]; rejections: string[] } {
  const limitMb = resolveMaxUploadMb(maxUploadMb);
  const maxBytes = limitMb * 1024 * 1024;
  const rejections: string[] = [];
  const valid = assets.filter((asset) => {
    if (asset.size != null && asset.size > maxBytes) {
      rejections.push(`${asset.name} exceeds the ${limitMb} MB limit`);
      return false;
    }
    return true;
  });
  return { valid, rejections };
}

export function attachmentStatusLabel(
  file: ProjectFile,
  progress?: number,
): string {
  switch (String(file.status).toUpperCase()) {
    case UserFileStatus.UPLOADING:
      return progress != null
        ? `Uploading… ${Math.round(progress * 100)}%`
        : "Uploading…";
    case UserFileStatus.PROCESSING:
      return "Processing…";
    case UserFileStatus.INDEXING:
      return "Indexing…";
    case UserFileStatus.DELETING:
      return "Deleting…";
    case UserFileStatus.FAILED:
      return "Failed";
    default:
      return extensionOf(file.name) || "File";
  }
}
