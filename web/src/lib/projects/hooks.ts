"use client";
import { useSeedRows, useSeeds } from "@/lib/dev/hooks";

import { useMemo } from "react";
import useSWR from "swr";
import { Project } from "@/lib/projects/types";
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
    accountProjects: data ?? [],
    projects: useSeedRows(data, useSeeds().projects) ?? [],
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
