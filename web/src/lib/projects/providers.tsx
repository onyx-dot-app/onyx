"use client";

import { useSearchParams } from "@opal/navigation";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useEffectEvent,
  useMemo,
  useState,
  useRef,
  ReactNode,
  Dispatch,
  SetStateAction,
} from "react";
import { useTranslations } from "next-intl";
import useSWR from "swr";
import { endIncognitoSession } from "@/app/app/services/lib";
import { errorHandlingFetcher, skipRetryOnAuthError } from "@/lib/fetcher";
import {
  UserFileStatus,
  type CategorizedFiles,
  type Project,
  type ProjectDetails,
  type ProjectFile,
  type UserFileDeleteResult,
} from "@/lib/projects/types";
import {
  fetchProjects as svcFetchProjects,
  createProject as svcCreateProject,
  uploadFiles as svcUploadFiles,
  isUploadCancelled,
  getRecentFiles as svcGetRecentFiles,
  getFilesInProject as svcGetFilesInProject,
  getProject as svcGetProject,
  getProjectInstructions as svcGetProjectInstructions,
  upsertProjectInstructions as svcUpsertProjectInstructions,
  getProjectDetails as svcGetProjectDetails,
  renameProject as svcRenameProject,
  deleteProject as svcDeleteProject,
  deleteUserFile as svcDeleteUserFile,
  getUserFileStatuses as svcGetUserFileStatuses,
  unlinkFileFromProject as svcUnlinkFileFromProject,
  linkFileToProject as svcLinkFileToProject,
} from "@/lib/projects/svc";
import { isFilePending } from "@/lib/projects/utils";
import { trackUpload } from "@/lib/projects/uploadProgress";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { useAppPosition } from "@/lib/navigation/hooks";
import { ChatFileType } from "@/app/app/types";
import { toast } from "@opal/layouts";
import { useProjects } from "@/lib/projects/hooks";
import { useSettings } from "@/lib/settings/hooks";
import { useIncognitoOptional } from "@/providers/IncognitoProvider";

export type { Project, ProjectFile } from "@/lib/projects/types";

// Helper to generate unique temp IDs
const generateTempId = () => {
  try {
    return `temp_${crypto.randomUUID()}`;
  } catch {
    // Extremely unlikely fallback
    return `temp_${Date.now()}_${Math.random().toString(36).slice(2, 11)}`;
  }
};

// Create optimistic file from File object
const createOptimisticFile = (
  file: File,
  projectId: number | null = null
): ProjectFile & { temp_id: string } => {
  const tempId = generateTempId();
  return {
    id: tempId, // Use temp ID as the actual ID initially
    file_id: tempId,
    name: file.name,
    project_id: projectId,
    user_id: null,
    created_at: new Date().toISOString(),
    status: UserFileStatus.UPLOADING,
    file_type: file.type,
    last_accessed_at: new Date().toISOString(),
    chat_file_type: ChatFileType.DOCUMENT,
    token_count: null,
    chunk_count: null,
    temp_id: tempId, // Store temp_id for mapping later
  };
};

interface ProjectsContextType {
  projects: Project[];
  recentFiles: ProjectFile[];
  currentProjectDetails: ProjectDetails | null;
  currentProjectId: number | null;
  currentMessageFiles: ProjectFile[];
  beginUpload: (
    files: File[],
    projectId?: number | null,
    onSuccess?: (uploaded: CategorizedFiles) => void,
    onFailure?: (failedTempIds: string[]) => void
  ) => Promise<ProjectFile[]>;
  allRecentFiles: ProjectFile[];
  allCurrentProjectFiles: ProjectFile[];
  isLoadingProjectDetails: boolean;
  setCurrentMessageFiles: Dispatch<SetStateAction<ProjectFile[]>>;
  upsertInstructions: (instructions: string) => Promise<void>;
  fetchProjects: () => Promise<Project[]>;
  createProject: (name: string) => Promise<Project>;
  renameProject: (projectId: number, name: string) => Promise<Project>;
  deleteProject: (projectId: number) => Promise<void>;
  uploadFiles: (
    files: File[],
    projectId?: number | null
  ) => Promise<CategorizedFiles>;
  getRecentFiles: () => Promise<ProjectFile[]>;
  getFilesInProject: (projectId: number) => Promise<ProjectFile[]>;
  refreshCurrentProjectDetails: () => Promise<void>;
  refreshRecentFiles: () => Promise<void>;
  deleteUserFile: (fileId: string) => Promise<UserFileDeleteResult>;
  unlinkFileFromProject: (projectId: number, fileId: string) => Promise<void>;
  linkFileToProject?: (projectId: number, file: ProjectFile) => void;
  lastFailedFiles: ProjectFile[];
  clearLastFailedFiles: () => void;
}

const ProjectsContext = createContext<ProjectsContextType | undefined>(
  undefined
);

interface ProjectsProviderProps {
  children: ReactNode;
}

export function ProjectsProvider({ children }: ProjectsProviderProps) {
  const t = useTranslations("chat");
  // Use SWR hook for projects list - no more SSR initial data
  const { projects, refreshProjects } = useProjects();
  // Uploads made in an incognito chat are tied to its session so the server
  // deletes them at teardown. Optional: falls back to disabled when no
  // IncognitoProvider is mounted above.
  const appPosition = useAppPosition();
  const incognitoCtx = useIncognitoOptional();
  const incognitoUploadsEnabled = incognitoCtx?.incognitoEnabled ?? false;
  const incognitoSessionId = incognitoUploadsEnabled
    ? (incognitoCtx?.incognitoSessionId ?? null)
    : null;
  const incognitoUploadSessionRef = useRef(incognitoSessionId);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- keeps the latest incognito session id in a ref that a finished upload, started by a handler, compares against
  useEffect(() => {
    incognitoUploadSessionRef.current = incognitoSessionId;
  }, [incognitoSessionId]);
  const [recentFiles, setRecentFiles] = useState<ProjectFile[]>([]);
  const [currentProjectDetails, setCurrentProjectDetails] =
    useState<ProjectDetails | null>(null);
  const searchParams = useSearchParams();
  const currentProjectIdRaw = searchParams.get(SEARCH_PARAM_NAMES.PROJECT_ID);
  const currentProjectId = currentProjectIdRaw
    ? Number.parseInt(currentProjectIdRaw)
    : null;
  const [currentMessageFiles, setCurrentMessageFiles] = useState<ProjectFile[]>(
    []
  );
  const pollIntervalRef = useRef<number | null>(null);
  const isPollingRef = useRef<boolean>(false);
  // A poll asked for while one runs, such as for a file attached again.
  const pollAgainRef = useRef<boolean>(false);
  // Cancelled uploads still being unlinked and deleted. The status poll does
  // not refresh while one runs: its list could still hold the file, and the
  // cleanup refreshes when it ends.
  const pendingCleanupsRef = useRef(0);
  const [lastFailedFiles, setLastFailedFiles] = useState<ProjectFile[]>([]);
  const [trackedUploadIds, setTrackedUploadIds] = useState<Set<string>>(
    new Set()
  );
  // The latest values, for the status poller to read after its request.
  const latestTrackedUploadIds = useEffectEvent(() => trackedUploadIds);
  const latestMessageFiles = useEffectEvent(() => currentMessageFiles);
  const [allRecentFiles, setAllRecentFiles] = useState<ProjectFile[]>([]);
  const [allCurrentProjectFiles, setAllCurrentProjectFiles] = useState<
    ProjectFile[]
  >([]);
  const [isLoadingProjectDetails, setIsLoadingProjectDetails] = useState(false);
  const projectToUploadFilesMapRef = useRef<Map<number, ProjectFile[]>>(
    new Map()
  );
  const settingsData = useSettings();
  const userFileMaxUploadSizeMb = settingsData.user_file_max_upload_size_mb;

  // SWR-backed fetch for recent files. Deduplicates across all mounts and
  // handles React StrictMode double-invocation without firing duplicate requests.
  const { data: recentFilesData, mutate: mutateRecentFiles } = useSWR<
    ProjectFile[]
  >("/api/user/files/recent", errorHandlingFetcher, {
    revalidateOnFocus: false,
    dedupingInterval: 60_000,
    onErrorRetry: skipRetryOnAuthError,
    onError: (err) =>
      console.error("[ProjectsContext] recent files fetch failed:", err),
  });

  // Use SWR's mutate to refresh projects - returns the new data
  const fetchProjects = useCallback(async (): Promise<Project[]> => {
    try {
      const result = await refreshProjects();
      return result ?? [];
    } catch (err) {
      return [];
    }
  }, [refreshProjects]);

  // Load full details for current project
  const refreshCurrentProjectDetails = useCallback(async () => {
    if (currentProjectId) {
      setIsLoadingProjectDetails(true);
      try {
        const details = await svcGetProjectDetails(currentProjectId);
        await fetchProjects();
        setCurrentProjectDetails(details);
        setAllCurrentProjectFiles(details.files || []);
        if (projectToUploadFilesMapRef.current.has(currentProjectId)) {
          setAllCurrentProjectFiles((prev) => [
            ...prev,
            ...(projectToUploadFilesMapRef.current.get(currentProjectId) || []),
          ]);
        }
      } finally {
        setIsLoadingProjectDetails(false);
      }
    }
  }, [
    fetchProjects,
    currentProjectId,
    setCurrentProjectDetails,
    projectToUploadFilesMapRef,
  ]);

  const upsertInstructions = useCallback(
    async (instructions: string) => {
      if (!currentProjectId) {
        throw new Error("No project selected");
      }
      await svcUpsertProjectInstructions(currentProjectId, instructions);
      await refreshCurrentProjectDetails();
    },
    [currentProjectId, refreshCurrentProjectDetails]
  );

  const createProject = useCallback(
    async (name: string): Promise<Project> => {
      try {
        const project: Project = await svcCreateProject(name);
        // Navigate to the newly created project's page
        appPosition.openProject(project.id);
        // Refresh list to keep order consistent with backend
        await fetchProjects();
        return project;
      } catch (err) {
        const message =
          err instanceof Error ? err.message : "Failed to create project";
        throw err;
      }
    },
    [fetchProjects, appPosition]
  );

  const renameProject = useCallback(
    async (projectId: number, name: string): Promise<Project> => {
      // Optimistically update project details UI if this is the current project
      if (currentProjectId === projectId) {
        setCurrentProjectDetails((prev) =>
          prev ? { ...prev, project: { ...prev.project, name } } : prev
        );
      }

      try {
        const updated = await svcRenameProject(projectId, name);
        // Refresh to get canonical state from server (SWR handles projects list)
        await fetchProjects();
        if (currentProjectId === projectId) {
          await refreshCurrentProjectDetails();
        }
        return updated;
      } catch (err) {
        // Refresh to restore on failure
        await fetchProjects();
        if (currentProjectId === projectId) {
          await refreshCurrentProjectDetails();
        }
        const message =
          err instanceof Error ? err.message : "Failed to rename project";
        throw err;
      }
    },
    [fetchProjects, currentProjectId, refreshCurrentProjectDetails]
  );

  const deleteProject = useCallback(
    async (projectId: number): Promise<void> => {
      await svcDeleteProject(projectId);
      await fetchProjects();
      if (currentProjectId === projectId) {
        setCurrentProjectDetails(null);
        setAllCurrentProjectFiles([]);
        projectToUploadFilesMapRef.current.delete(projectId);
        appPosition.openNewSession();
      }
    },
    [fetchProjects, currentProjectId, projectToUploadFilesMapRef, appPosition]
  );

  const getRecentFiles = useCallback(async (): Promise<ProjectFile[]> => {
    try {
      const data: ProjectFile[] = await svcGetRecentFiles();
      return data;
    } catch (err) {
      const message =
        err instanceof Error ? err.message : "Failed to fetch recent files";
      return [];
    }
  }, []);

  const refreshRecentFiles = useCallback(async () => {
    await mutateRecentFiles();
  }, [mutateRecentFiles]);

  const removeOptimisticFilesByTempIds = useCallback(
    (optimisticTempIds: Set<string>, projectId?: number | null) => {
      // Remove from recent optimistic list
      setAllRecentFiles((prev) =>
        prev.filter((f) => !f.temp_id || !optimisticTempIds.has(f.temp_id))
      );

      // Remove from current message files if present
      setCurrentMessageFiles((prev) =>
        prev.filter((f) => !f.temp_id || !optimisticTempIds.has(f.temp_id))
      );

      // Remove from project optimistic list
      if (projectId) {
        setAllCurrentProjectFiles((prev) =>
          prev.filter((f) => !f.temp_id || !optimisticTempIds.has(f.temp_id))
        );

        // Clear the tracked optimistic files for this project
        let projectIdToFiles: ProjectFile[] =
          projectToUploadFilesMapRef.current.get(projectId) || [];
        projectIdToFiles = projectIdToFiles.filter(
          (f: ProjectFile) => !f.temp_id || !optimisticTempIds.has(f.temp_id)
        );
        projectToUploadFilesMapRef.current.set(projectId, projectIdToFiles);
      }
    },
    [projectToUploadFilesMapRef]
  );

  const beginUpload = useCallback(
    async (
      files: File[],
      projectId?: number | null,
      onSuccess?: (uploaded: CategorizedFiles) => void,
      onFailure?: (failedTempIds: string[]) => void
    ): Promise<ProjectFile[]> => {
      const rawMax = userFileMaxUploadSizeMb;

      const oversizedFiles =
        rawMax && rawMax > 0
          ? files.filter((file) => file.size > rawMax * 1024 * 1024)
          : [];
      const validFiles =
        rawMax && rawMax > 0
          ? files.filter((file) => file.size <= rawMax * 1024 * 1024)
          : files;

      if (oversizedFiles.length > 0) {
        const skippedNames = oversizedFiles.map((file) => file.name).join(", ");
        toast.warning(
          t("projects.uploads.oversized.toast", {
            count: oversizedFiles.length,
            max: rawMax ?? 0,
            names: skippedNames,
          })
        );
      }

      if (validFiles.length === 0) {
        onFailure?.([]);
        return [];
      }

      // One optimistic file for each file, in order, so files of one name
      // keep their own temporary IDs.
      const optimisticFiles = validFiles.map((f) =>
        createOptimisticFile(f, projectId)
      );
      const tempIds = optimisticFiles.map((f) => f.temp_id);
      if (!incognitoUploadsEnabled) {
        setAllRecentFiles((prev) => [...optimisticFiles, ...prev]);
      }
      if (projectId && !incognitoUploadsEnabled) {
        setAllCurrentProjectFiles((prev) => [...optimisticFiles, ...prev]);
        projectToUploadFilesMapRef.current.set(projectId, optimisticFiles);
      }
      const upload = trackUpload(tempIds);
      let settledFiles: ProjectFile[] = [];
      // The cleanup of cancelled files; the refresh waits for it, so it does
      // not list a file that is still linked.
      let cleanup: Promise<unknown> = Promise.resolve();
      svcUploadFiles(
        validFiles,
        projectId,
        tempIds,
        incognitoSessionId,
        upload.options
      )
        .then((uploaded) => {
          if (
            incognitoSessionId &&
            incognitoUploadSessionRef.current !== incognitoSessionId
          ) {
            void endIncognitoSession(incognitoSessionId).catch((error) =>
              console.error(
                "Failed to clean up discarded private upload:",
                error
              )
            );
            return;
          }
          // A file the user removed while its batch uploaded is deleted again.
          const cancelledTempIds = new Set(
            tempIds.filter((tempId) => upload.isCancelled(tempId))
          );
          const isCancelled = (f: ProjectFile) =>
            Boolean(f.temp_id && cancelledTempIds.has(f.temp_id));
          const cancelledFiles = (uploaded.user_files || []).filter(
            isCancelled
          );
          if (cancelledFiles.length > 0) pendingCleanupsRef.current++;
          cleanup = Promise.all(
            cancelledFiles.map((f) =>
              (async () => {
                // The delete keeps a file that a project links, so a project
                // upload is unlinked first.
                if (projectId) {
                  await svcUnlinkFileFromProject(projectId, f.id);
                }
                const result = await svcDeleteUserFile(f.id);
                if (result.has_associations) {
                  throw new Error("The cancelled upload is still linked");
                }
              })().catch((error: unknown) =>
                console.error("Failed to delete a cancelled upload:", error)
              )
            )
          ).finally(() => {
            if (cancelledFiles.length > 0) pendingCleanupsRef.current--;
          });
          if (cancelledTempIds.size > 0) {
            removeOptimisticFilesByTempIds(cancelledTempIds, projectId);
          }
          const uploadedFiles = (uploaded.user_files || []).filter(
            (f) => !isCancelled(f)
          );
          settledFiles = uploadedFiles;
          const tempIdToUploadedFileMap = new Map(
            uploadedFiles.map((f) => [f.temp_id, f])
          );

          setAllRecentFiles((prev) =>
            prev.map((f) => {
              if (f.temp_id) {
                const u = tempIdToUploadedFileMap.get(f.temp_id);
                return u ? { ...f, ...u } : f;
              }
              return f;
            })
          );
          setCurrentMessageFiles((prev) =>
            prev.map((f) => {
              if (f.temp_id) {
                const u = tempIdToUploadedFileMap.get(f.temp_id);
                return u ? { ...f, ...u } : f;
              }
              return f;
            })
          );
          if (projectId) {
            setAllCurrentProjectFiles((prev) =>
              prev.map((f) => {
                if (f.temp_id) {
                  const u = tempIdToUploadedFileMap.get(f.temp_id);
                  return u ? { ...f, ...u } : f;
                }
                return f;
              })
            );
            projectToUploadFilesMapRef.current.set(projectId, []);
          }
          const rejected_files = uploaded.rejected_files || [];

          if (rejected_files.length > 0) {
            const uniqueReasons = new Set(
              rejected_files.map((rejected_file) => rejected_file.reason)
            );
            const detailsParts = Array.from(uniqueReasons);

            toast.warning(
              t("projects.uploads.rejected.toast", {
                details: detailsParts.join(" | "),
              })
            );

            // A file that the server did not return was rejected.
            const failedTempIds = tempIds.filter(
              (tempId) =>
                !tempIdToUploadedFileMap.has(tempId) &&
                !cancelledTempIds.has(tempId)
            );
            removeOptimisticFilesByTempIds(new Set(failedTempIds), projectId);
            if (failedTempIds.length > 0) {
              onFailure?.(failedTempIds);
            }
          }
          if (uploadedFiles.length > 0) {
            setTrackedUploadIds((prev) => {
              const next = new Set(prev);
              for (const f of uploadedFiles) next.add(f.id);
              return next;
            });
          }
          onSuccess?.({ ...uploaded, user_files: uploadedFiles });
        })
        .catch((err: unknown) => {
          // Roll back optimistic inserts on failure
          const optimisticTempIds = new Set(
            optimisticFiles
              .map((f) => f.temp_id)
              .filter((id): id is string => Boolean(id))
          );

          removeOptimisticFilesByTempIds(optimisticTempIds, projectId);

          if (!isUploadCancelled(err)) {
            toast.error(t("projects.uploads.failed.toast"));
          }

          onFailure?.(Array.from(optimisticTempIds));
        })
        .finally(() => {
          upload.finish(settledFiles);
          void cleanup.then(() => {
            if (projectId && currentProjectId === projectId) {
              refreshCurrentProjectDetails();
            }
            refreshRecentFiles();
          });
        });
      return optimisticFiles;
    },
    [
      currentProjectId,
      refreshCurrentProjectDetails,
      refreshRecentFiles,
      removeOptimisticFilesByTempIds,
      userFileMaxUploadSizeMb,
      incognitoUploadsEnabled,
      incognitoSessionId,
      t,
    ]
  );

  const uploadFiles = useCallback(
    async (
      files: File[],
      projectId?: number | null
    ): Promise<CategorizedFiles> => {
      const uploaded: CategorizedFiles = await svcUploadFiles(
        files,
        projectId,
        undefined,
        incognitoSessionId
      );
      const uploadedFiles = uploaded.user_files || [];
      // Track these uploaded file IDs for targeted polling
      if (uploadedFiles.length > 0) {
        setTrackedUploadIds((prev) => {
          const next = new Set(prev);
          for (const f of uploadedFiles) next.add(f.id);
          return next;
        });
      }

      // Refresh canonical sources instead of manual merges
      if (projectId && currentProjectId === projectId) {
        await refreshCurrentProjectDetails();
      }
      await refreshRecentFiles();
      return uploaded;
    },
    [
      currentProjectId,
      refreshCurrentProjectDetails,
      refreshRecentFiles,
      incognitoUploadsEnabled,
      incognitoUploadsEnabled,
    ]
  );

  const getFilesInProject = useCallback(
    async (projectId: number): Promise<ProjectFile[]> => {
      try {
        const data: ProjectFile[] = await svcGetFilesInProject(projectId);
        return data;
      } catch (err) {
        const message =
          err instanceof Error ? err.message : "Failed to fetch project files";
        return [];
      }
    },
    []
  );

  // Files attached from recents or a project can still be processing; poll
  // them too so their status does not stay pending. Each attach registers
  // once, so a file the server stops reporting is not re-polled forever.
  const [autoTracked, setAutoTracked] = useState<{
    files: ProjectFile[];
    ids: ReadonlySet<string>;
  }>(() => ({ files: currentMessageFiles, ids: new Set() }));
  if (autoTracked.files !== currentMessageFiles) {
    const attachedIds = new Set(currentMessageFiles.map((f) => f.id));
    const ids = new Set(
      Array.from(autoTracked.ids).filter((id) => attachedIds.has(id))
    );
    // A completed file has no status left to poll, and a sent message's file
    // may have no user file id to poll with.
    const toTrack = currentMessageFiles
      .filter(
        (f) =>
          f.status !== UserFileStatus.UPLOADING &&
          isFilePending(f.status) &&
          !ids.has(f.id)
      )
      .map((f) => f.id);
    toTrack.forEach((id) => ids.add(id));
    setAutoTracked({ files: currentMessageFiles, ids });
    if (toTrack.length > 0) {
      setTrackedUploadIds((prev) => {
        if (toTrack.every((id) => prev.has(id))) return prev;
        const next = new Set(prev);
        toTrack.forEach((id) => next.add(id));
        return next;
      });
    }
  }

  // Sync SWR-fetched recent files into local state. On first arrival, seed
  // allRecentFiles as well. Subsequent updates only touch recentFiles so the
  // merge below can non-destructively apply them to allRecentFiles.
  const [syncedRecentFilesData, setSyncedRecentFilesData] = useState<
    ProjectFile[] | undefined
  >(undefined);
  if (recentFilesData && recentFilesData !== syncedRecentFilesData) {
    setSyncedRecentFilesData(recentFilesData);
    setRecentFiles(recentFilesData);
    if (syncedRecentFilesData === undefined) {
      setAllRecentFiles(recentFilesData);
    }
  }

  const [mergedRecentFiles, setMergedRecentFiles] = useState(recentFiles);
  if (mergedRecentFiles !== recentFiles) {
    setMergedRecentFiles(recentFiles);
    setAllRecentFiles((prev) =>
      prev.map((f) => {
        const newFile = recentFiles.find((f2) => f2.id === f.id);
        return newFile ? { ...f, ...newFile } : f;
      })
    );
  }

  // Clear project details when switching projects to show skeleton
  const [detailsProjectId, setDetailsProjectId] = useState(currentProjectId);
  if (!Object.is(detailsProjectId, currentProjectId)) {
    setDetailsProjectId(currentProjectId);
    setCurrentProjectDetails(null);
    setAllCurrentProjectFiles([]);
  }

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- loads the selected project's details from the server
  useEffect(() => {
    if (currentProjectId) {
      refreshCurrentProjectDetails();
    }
  }, [currentProjectId, refreshCurrentProjectDetails]);

  // Targeted polling for tracked uploaded files only
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- interval that polls the server for the status of tracked uploads
  useEffect(() => {
    const shouldPoll = trackedUploadIds.size > 0;

    const poll = async () => {
      if (isPollingRef.current) {
        pollAgainRef.current = true;
        return;
      }
      isPollingRef.current = true;
      // The latest set, so a poll run again after the one in flight asks for
      // files tracked meanwhile.
      const ids = Array.from(latestTrackedUploadIds());
      try {
        if (ids.length === 0) return;
        const statuses = await svcGetUserFileStatuses(ids);
        if (!statuses) return;
        const requestedIds = new Set(ids);
        const statusById = new Map(statuses.map((f) => [f.id, f]));

        // Newly-failed detection uses the last committed snapshot.
        // setLastFailedFiles (it drives the failure toast downstream) must
        // stay outside the state updater.
        const currentMessageFilesSnapshot = latestMessageFiles();
        const newlyFailedLocal: ProjectFile[] = [];
        for (const f of currentMessageFilesSnapshot) {
          const latest = statusById.get(f.id);
          if (
            latest &&
            String(latest.status).toLowerCase() === "failed" &&
            String(f.status).toLowerCase() !== "failed"
          ) {
            newlyFailedLocal.push(latest);
          }
        }

        // Merge statuses into whatever the files are now. A snapshot here
        // would clobber adds/removes that landed during the fetch.
        setCurrentMessageFiles((prev) => {
          let changed = false;
          const next: ProjectFile[] = [];
          for (const f of prev) {
            const latest = statusById.get(f.id);
            if (!latest && requestedIds.has(f.id)) {
              changed = true;
              continue;
            }
            if (latest) {
              const latestStatus = String(latest.status).toLowerCase();
              if (latestStatus === "failed") {
                changed = true;
                continue;
              }
              if (
                latest.status !== f.status ||
                latest.name !== f.name ||
                latest.file_type !== f.file_type
              ) {
                next.push({ ...f, ...latest });
                changed = true;
                continue;
              }
            }
            next.push(f);
          }
          return changed ? next : prev;
        });
        if (newlyFailedLocal.length > 0) {
          setLastFailedFiles(newlyFailedLocal);
        }

        // Update currentProjectDetails.files with latest statuses
        setCurrentProjectDetails((prev) => {
          if (!prev || !prev.files || prev.files.length === 0) return prev;
          let changed = false;
          const nextFiles = prev.files.map((f): ProjectFile => {
            const latest = statusById.get(f.id);
            if (latest) {
              if (
                latest.status !== f.status ||
                latest.name !== f.name ||
                latest.file_type !== f.file_type
              ) {
                changed = true;
                return { ...f, ...latest };
              }
            }
            return f;
          });
          return changed
            ? ({ ...prev, files: nextFiles } satisfies ProjectDetails)
            : prev;
        });

        // Update recent files list inline as well
        setRecentFiles((prev) => {
          if (prev.length === 0) return prev;
          let changed = false;
          const map = new Map(prev.map((f) => [f.id, f]));
          for (const latest of statuses) {
            const id = latest.id;
            if (map.has(id)) {
              const prevVal = map.get(id)!;
              if (
                latest.status !== prevVal.status ||
                latest.name !== prevVal.name ||
                latest.file_type !== prevVal.file_type
              ) {
                map.set(id, latest);
                changed = true;
              }
            }
          }
          return changed ? Array.from(map.values()) : prev;
        });

        // Remove completed/skipped/failed from tracking
        const finishedIds = new Set<string>();
        const newlyFailed: ProjectFile[] = [];
        for (const f of statuses) {
          const s = String(f.status).toLowerCase();
          if (s === "completed" || s === "skipped") {
            finishedIds.add(f.id);
          } else if (s === "failed") {
            finishedIds.add(f.id);
            newlyFailed.push(f);
          }
        }
        // Requested ids the server no longer reports are deleted files: stop
        // tracking them.
        for (const id of ids) {
          if (!statusById.has(id)) {
            finishedIds.add(id);
          }
        }
        if (newlyFailed.length > 0) {
          setLastFailedFiles(newlyFailed);
        }
        // Remove from the latest set, not this poll's snapshot, so ids
        // registered while the request was in flight stay tracked.
        const remaining = new Set(
          Array.from(latestTrackedUploadIds()).filter(
            (id) => !finishedIds.has(id)
          )
        );
        setTrackedUploadIds((prev) => {
          if (!Array.from(prev).some((id) => finishedIds.has(id))) return prev;
          return new Set(Array.from(prev).filter((id) => !finishedIds.has(id)));
        });

        // If all tracked uploads finished (completed or failed), do a single refresh
        if (remaining.size === 0 && pendingCleanupsRef.current === 0) {
          if (currentProjectId) {
            await refreshCurrentProjectDetails();
          }
          await refreshRecentFiles();
        }
      } finally {
        isPollingRef.current = false;
        if (pollAgainRef.current) {
          pollAgainRef.current = false;
          void poll();
        }
      }
    };

    if (shouldPoll && pollIntervalRef.current === null) {
      // Kick once immediately, then start interval
      poll();
      pollIntervalRef.current = window.setInterval(poll, 3000);
    }

    if (!shouldPoll && pollIntervalRef.current !== null) {
      window.clearInterval(pollIntervalRef.current);
      pollIntervalRef.current = null;
    }

    return () => {
      if (pollIntervalRef.current !== null) {
        window.clearInterval(pollIntervalRef.current);
        pollIntervalRef.current = null;
      }
    };
  }, [
    trackedUploadIds,
    currentProjectId,
    refreshCurrentProjectDetails,
    refreshRecentFiles,
  ]);

  const value: ProjectsContextType = useMemo(
    () => ({
      projects,
      recentFiles,
      currentProjectDetails,
      currentProjectId,
      currentMessageFiles,
      allRecentFiles,
      allCurrentProjectFiles,
      isLoadingProjectDetails,
      beginUpload,
      setCurrentMessageFiles,
      upsertInstructions,
      fetchProjects,
      createProject,
      renameProject,
      deleteProject,
      uploadFiles,
      getRecentFiles,
      getFilesInProject,
      refreshCurrentProjectDetails,
      refreshRecentFiles,
      lastFailedFiles,
      clearLastFailedFiles: () => setLastFailedFiles([]),
      deleteUserFile: async (fileId: string) => {
        const result = await svcDeleteUserFile(fileId);
        // If no associations, backend enqueues deletion and status moves to DELETING; refresh lists
        if (!result.has_associations) {
          if (currentProjectId) {
            await refreshCurrentProjectDetails();
          }
          await refreshRecentFiles();
        }
        return result;
      },
      unlinkFileFromProject: async (projectId: number, fileId: string) => {
        const file = allCurrentProjectFiles.find((f) => f.id === fileId);
        if (!file) return;
        setAllCurrentProjectFiles((prev) =>
          prev.filter((f) => f.id !== file.id)
        );
        svcUnlinkFileFromProject(projectId, file.id).then(async (result) => {
          if (result.ok) {
            if (currentProjectId === projectId) {
              await refreshCurrentProjectDetails();
            }
            await refreshRecentFiles();
          } else {
            if (currentProjectId === projectId) {
              setAllCurrentProjectFiles((prev) => [file, ...prev]);
            }
          }
        });
      },
      linkFileToProject: async (projectId: number, file: ProjectFile) => {
        const existing = allCurrentProjectFiles.find((f) => f.id === file.id);
        if (existing) return;
        setAllCurrentProjectFiles((prev) => [file, ...prev]);
        svcLinkFileToProject(projectId, file.id).then(async (result) => {
          if (result.ok) {
            if (currentProjectId === projectId) {
              await refreshCurrentProjectDetails();
            }
            await refreshRecentFiles();
          } else {
            if (currentProjectId === projectId) {
              setAllCurrentProjectFiles((prev) =>
                prev.filter((f) => f.id !== file.id)
              );
            }
          }
        });
      },
    }),
    [
      projects,
      recentFiles,
      currentProjectDetails,
      currentProjectId,
      currentMessageFiles,
      allRecentFiles,
      allCurrentProjectFiles,
      isLoadingProjectDetails,
      beginUpload,
      setCurrentMessageFiles,
      upsertInstructions,
      fetchProjects,
      createProject,
      renameProject,
      deleteProject,
      uploadFiles,
      getRecentFiles,
      getFilesInProject,
      refreshCurrentProjectDetails,
      refreshRecentFiles,
      lastFailedFiles,
    ]
  );

  return (
    <ProjectsContext.Provider value={value}>
      {children}
    </ProjectsContext.Provider>
  );
}

export function useProjectsContext(): ProjectsContextType {
  const ctx = useContext(ProjectsContext);
  if (!ctx) {
    throw new Error(
      "useProjectsContext must be used within a ProjectsProvider"
    );
  }
  return ctx;
}
