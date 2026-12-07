import { UserFileStatus, type ProjectFile } from "@/chat/contracts/projects";
import type { FileDescriptor } from "@/chat/interfaces";

export function projectFileToFileDescriptor(file: ProjectFile): FileDescriptor {
  return {
    id: file.file_id,
    type: file.chat_file_type,
    name: file.name,
    user_file_id: file.id,
  };
}

export function projectFilesToFileDescriptors(
  files: ProjectFile[],
): FileDescriptor[] {
  return files.map(projectFileToFileDescriptor);
}

export function fileDescriptorToDisplayFile(
  descriptor: FileDescriptor,
): ProjectFile {
  return {
    id: descriptor.user_file_id ?? descriptor.id,
    name: descriptor.name ?? "File",
    file_id: descriptor.id,
    status: UserFileStatus.COMPLETED,
    chat_file_type: descriptor.type,
    token_count: null,
    created_at: "",
  };
}
