import type {
  ProjectOrderRequest,
  RejectedFile,
  UserFileDeleteResult,
} from "@onyx-ai/shared/api";
import { groupFiles } from "@/lib/uploadGroups";
import type {
  Project,
  CategorizedFiles,
  ProjectFile,
  UserFileStatus,
  ProjectDetails,
} from "@/lib/projects/types";

const requestError = (action: string, status: number): Error =>
  new Error(`${action} failed (Status: ${status})`);

const handleRequestError = (action: string, response: Response): never => {
  throw requestError(action, response.status);
};

export async function fetchProjects(): Promise<Project[]> {
  const response = await fetch("/api/user/projects");
  if (!response.ok) {
    handleRequestError("Fetch projects", response);
  }
  return response.json();
}

export async function createProject(name: string): Promise<Project> {
  const response = await fetch(
    `/api/user/projects/create?name=${encodeURIComponent(name)}`,
    { method: "POST" }
  );
  if (!response.ok) {
    handleRequestError("Create project", response);
  }
  return response.json();
}

export interface UploadFilesOptions {
  /** Called with the fraction of the request body sent, from 0 to 1. */
  onProgress?: (progress: number) => void;
  signal?: AbortSignal;
}

export function isUploadCancelled(error: unknown): boolean {
  return error instanceof Error && error.name === "AbortError";
}

export interface UploadedFiles extends CategorizedFiles {
  /** A later request failed, so the files from there on were not uploaded. */
  interrupted?: boolean;
}

/**
 * Uploads the files in as many requests as the server's file limit needs, one
 * after the other. When a later request fails, the files of the earlier ones
 * are saved, so the result has those files and `interrupted`.
 */
export async function uploadFiles(
  files: File[],
  projectId?: number | null,
  // The temporary ID of each file, in order; the server returns each with
  // its file.
  tempIds?: string[],
  incognitoSessionId?: string | null,
  options: UploadFilesOptions = {}
): Promise<UploadedFiles> {
  const { onProgress, signal } = options;
  // One more byte for each file, so empty files count too.
  const weigh = (group: File[]) =>
    group.reduce((sum, file) => sum + file.size + 1, 0);
  const totalWeight = weigh(files);
  const uploaded: UploadedFiles = { user_files: [], rejected_files: [] };
  let sentCount = 0;
  let sentWeight = 0;
  for (const group of groupFiles(files)) {
    const groupWeight = weigh(group);
    try {
      const result = await uploadFileGroup(
        group,
        projectId,
        tempIds?.slice(sentCount, sentCount + group.length),
        incognitoSessionId,
        {
          signal,
          onProgress: (progress) =>
            onProgress?.((sentWeight + progress * groupWeight) / totalWeight),
        }
      );
      uploaded.user_files.push(...result.user_files);
      uploaded.rejected_files.push(...result.rejected_files);
    } catch (error) {
      if (sentCount === 0) throw error;
      return { ...uploaded, interrupted: true };
    }
    sentCount += group.length;
    sentWeight += groupWeight;
  }
  return uploaded;
}

// fetch cannot report upload progress, so this uses XMLHttpRequest.
function uploadFileGroup(
  files: File[],
  projectId: number | null | undefined,
  tempIds: string[] | undefined,
  incognitoSessionId: string | null | undefined,
  { onProgress, signal }: UploadFilesOptions
): Promise<CategorizedFiles> {
  const formData = new FormData();
  files.forEach((file) => formData.append("files", file));
  if (projectId !== undefined && projectId !== null) {
    formData.append("project_id", String(projectId));
  }
  // Names the session before it exists, so the server owns the privacy call.
  if (incognitoSessionId) {
    formData.append("incognito_session_id", incognitoSessionId);
  }
  if (tempIds !== undefined) {
    formData.append("temp_ids", JSON.stringify(tempIds));
  }

  return new Promise<CategorizedFiles>((resolve, reject) => {
    const cancelled = () => {
      const error = new Error("Upload cancelled");
      error.name = "AbortError";
      return error;
    };
    if (signal?.aborted) {
      reject(cancelled());
      return;
    }
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/user/projects/file/upload");
    if (onProgress) {
      xhr.upload.addEventListener("progress", (event) => {
        if (event.lengthComputable && event.total > 0) {
          onProgress(event.loaded / event.total);
        }
      });
    }
    xhr.addEventListener("load", () => {
      if (xhr.status < 200 || xhr.status >= 300) {
        reject(requestError("Upload files", xhr.status));
        return;
      }
      try {
        resolve(JSON.parse(xhr.responseText));
      } catch (error) {
        reject(error);
      }
    });
    xhr.addEventListener("error", () =>
      reject(new Error("Upload files failed"))
    );
    xhr.addEventListener("abort", () => reject(cancelled()));
    // The server saves the files of a body it has in full, and the caller needs
    // their IDs to delete them. An abort then only stops the later requests.
    let sent = false;
    xhr.upload.addEventListener("load", () => {
      sent = true;
    });
    signal?.addEventListener(
      "abort",
      () => {
        if (!sent) xhr.abort();
      },
      { once: true }
    );
    xhr.send(formData);
  });
}

export async function getRecentFiles(): Promise<ProjectFile[]> {
  const response = await fetch(`/api/user/files/recent`);
  if (!response.ok) {
    handleRequestError("Fetch recent files", response);
  }
  return response.json();
}

export async function getFilesInProject(
  projectId: number
): Promise<ProjectFile[]> {
  const response = await fetch(`/api/user/projects/files/${projectId}`);
  if (!response.ok) {
    handleRequestError("Fetch project files", response);
  }
  return response.json();
}

export async function getProject(projectId: number): Promise<Project> {
  const response = await fetch(`/api/user/projects/${projectId}`);
  if (!response.ok) {
    handleRequestError("Fetch project", response);
  }
  return response.json();
}

export async function renameProject(
  projectId: number,
  name: string
): Promise<Project> {
  const response = await fetch(`/api/user/projects/${projectId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
  if (!response.ok) {
    handleRequestError("Rename project", response);
  }
  return response.json();
}

/** Puts the user's projects in this order, and returns them in it. */
export async function setProjectOrder(
  projectIds: number[]
): Promise<Project[]> {
  const body: ProjectOrderRequest = { project_ids: projectIds };
  const response = await fetch("/api/user/projects/order", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    handleRequestError("Reorder projects", response);
  }
  return response.json();
}

export async function deleteProject(projectId: number): Promise<void> {
  const response = await fetch(`/api/user/projects/${projectId}`, {
    method: "DELETE",
  });
  if (!response.ok) {
    handleRequestError("Delete project", response);
  }
}

export async function upsertProjectInstructions(
  projectId: number,
  instructions: string
): Promise<string | null> {
  const response = await fetch(`/api/user/projects/${projectId}/instructions`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ instructions }),
  });
  if (!response.ok) {
    handleRequestError("Update project instructions", response);
  }
  const data: { instructions: string | null } = await response.json();
  return data.instructions ?? null;
}

export async function getProjectDetails(
  projectId: number
): Promise<ProjectDetails> {
  const response = await fetch(`/api/user/projects/${projectId}/details`);
  if (!response.ok) {
    handleRequestError("Fetch project details", response);
  }
  return response.json();
}

export async function unlinkFileFromProject(
  projectId: number,
  fileId: string
): Promise<Response> {
  const response = await fetch(
    `/api/user/projects/${encodeURIComponent(
      projectId
    )}/files/${encodeURIComponent(fileId)}`,
    { method: "DELETE" }
  );
  if (!response.ok) {
    handleRequestError("Unlink file from project", response);
  }
  return response;
}

export async function linkFileToProject(
  projectId: number,
  fileId: string
): Promise<Response> {
  const response = await fetch(
    `/api/user/projects/${encodeURIComponent(
      projectId
    )}/files/${encodeURIComponent(fileId)}`,
    { method: "POST" }
  );
  if (!response.ok) {
    handleRequestError("Link file to project", response);
  }
  return response;
}

export async function deleteUserFile(
  fileId: string
): Promise<UserFileDeleteResult> {
  const response = await fetch(
    `/api/user/projects/file/${encodeURIComponent(fileId)}`,
    {
      method: "DELETE",
    }
  );
  if (!response.ok) {
    handleRequestError("Delete file", response);
  }
  return await response.json();
}

export async function getUserFileStatuses(
  fileIds: string[]
): Promise<ProjectFile[]> {
  const response = await fetch(`/api/user/projects/file/statuses`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ file_ids: fileIds }),
  });
  if (!response.ok) {
    handleRequestError("Fetch file statuses", response);
  }
  return response.json();
}

export async function getProjectTokenCount(projectId: number): Promise<number> {
  const response = await fetch(
    `/api/user/projects/${encodeURIComponent(projectId)}/token-count`
  );
  if (!response.ok) {
    return 0;
  }
  const data: { total_tokens: number } = await response.json();
  return data.total_tokens ?? 0;
}

export async function moveChatSession(
  projectId: number,
  chatSessionId: string
): Promise<boolean> {
  const response = await fetch(
    `/api/user/projects/${projectId}/move_chat_session`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chat_session_id: chatSessionId }),
    }
  );
  if (!response.ok) {
    handleRequestError("Move chat session", response);
  }
  return response.ok;
}

export async function removeChatSessionFromProject(
  chatSessionId: string
): Promise<boolean> {
  const response = await fetch(`/api/user/projects/remove_chat_session`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ chat_session_id: chatSessionId }),
  });
  if (!response.ok) {
    handleRequestError("Remove chat session from project", response);
  }
  return response.ok;
}
