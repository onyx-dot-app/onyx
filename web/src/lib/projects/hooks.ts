"use client";

import { useMemo } from "react";
import useSWR from "swr";
import type { Project, ProjectFile } from "@/lib/projects/types";
import { getProjectTokenCount } from "@/lib/projects/svc";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import { useAppPosition } from "@/lib/navigation/hooks";
import { useUploadProgressStore } from "@/lib/projects/uploadProgress";

export function useProjects() {
  const { data, error, mutate } = useSWR<Project[]>(
    SWR_KEYS.userProjects,
    errorHandlingFetcher,
    {
      revalidateOnFocus: false,
      revalidateIfStale: false,
      dedupingInterval: 30000,
    }
  );

  return {
    projects: data ?? [],
    isLoading: !error && !data,
    error,
    refreshProjects: mutate,
  };
}

/**
 * The project the user is currently inside: either the open project page, or
 * the project that owns the open chat.
 *
 * A chat's project is found by searching for the project that lists it. The URL
 * cannot answer this on its own — `projectId` is dropped once a chat opens (see
 * `PARAMS_TO_SKIP` in `app/app/services/lib.tsx`), so a chat URL carries no
 * project context.
 */
export function useActiveProject(): Project | null {
  const appPosition = useAppPosition();
  const { projects } = useProjects();

  return useMemo(() => {
    const projectId = appPosition.project();
    if (projectId !== null) {
      return projects.find((project) => project.id === projectId) ?? null;
    }

    const chatId = appPosition.chat();
    if (chatId !== null) {
      return (
        projects.find((project) =>
          project.chat_sessions.some((session) => session.id === chatId)
        ) ?? null
      );
    }

    return null;
  }, [appPosition, projects]);
}

/** The fraction of the file's upload request sent, once known. */
export function useUploadProgress(tempId: string): number | undefined {
  return useUploadProgressStore((state) => state.progressByTempId[tempId]);
}

/** Changes each time a held upload settles (`holdUploads`). */
export function useHeldUploadsSettled(): number {
  return useUploadProgressStore((state) => state.heldSettled);
}

/**
 * The tokens in a project's files, or 0 with no project or on an error. The
 * file states join the key, so a finished upload fetches the count again.
 */
export function useProjectTokenCount(
  projectId: number | null,
  files: ProjectFile[] | undefined
): number {
  const filesSignature = (files ?? [])
    .map((file) => `${file.id}:${file.status}`)
    .join(",");
  const key =
    projectId === null
      ? null
      : SWR_KEYS.projectTokenCountForFiles(projectId, filesSignature);
  const { data, error } = useSWR<number, Error>(
    key,
    ([, id]: [string, number, string]) => getProjectTokenCount(id),
    { keepPreviousData: true }
  );
  // keepPreviousData would show the last good count over a failed fetch.
  return key && !error ? (data ?? 0) : 0;
}
