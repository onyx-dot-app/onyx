"use client";

import type { UserFileDeleteResult } from "@onyx-ai/shared/api";
import { useSearchParams } from "@opal/navigation";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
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

const generateTempId = () => {
  try {
    return `temp_${crypto.randomUUID()}`;
  } catch {
    return `temp_${Date.now()}_${Math.random().toString(36).slice(2, 11)}`;
  }
};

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
  /**
   * The details are the ones the page showed last, kept while the provider
   * loads them again. They are for display: an edit must wait for the load.
   */
  isProjectDetailsRetained: boolean;
  /** The last read of the current project's details failed. */
  isProjectDetailsLoadFailed: boolean;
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
  const { accountProjects: projects, refreshProjects } = useProjects();
  // Uploads made in an incognito chat are tied to its session so the server
  // deletes them at teardown. Optional: falls back to disabled when no
  // IncognitoProvider is mounted above.
  // Read through a ref: the position is a new object on each URL change, and
  // as a dependency it would change this context for every consumer.
  const appPosition = useAppPosition();
  const appPositionRef = useRef(appPosition);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- keeps the latest app position in a ref that the project handlers read to navigate
  useEffect(() => {
    appPositionRef.current = appPosition;
  });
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
  const currentProjectIdRaw = useSearchParams().get(
    SEARCH_PARAM_NAMES.PROJECT_ID
  );
  const currentProjectId = currentProjectIdRaw
    ? Number.parseInt(currentProjectIdRaw)
    : null;
  const [currentMessageFiles, setMessageFiles] = useState<ProjectFile[]>([]);
  // An empty list over an empty list is no change. A new array would render
  // every reader of this context again, such as each chat row of the sidebar
  // on each chat switch.
  const setCurrentMessageFiles: Dispatch<SetStateAction<ProjectFile[]>> =
    useCallback(
      (next) =>
        setMessageFiles((previous) => {
          const files = typeof next === "function" ? next(previous) : next;
          return previous.length === 0 && files.length === 0 ? previous : files;
        }),
      []
    );
  const currentMessageFilesRef = useRef<ProjectFile[]>([]);
  const pollIntervalRef = useRef<number | null>(null);
  const isPollingRef = useRef<boolean>(false);
  const pollAgainRef = useRef<boolean>(false);
  // Cancelled uploads still being unlinked and deleted. The status poll does
  // not refresh while one runs: its list could still hold the file, and the
  // cleanup refreshes when it ends.
  const pendingCleanupsRef = useRef(0);
  const [lastFailedFiles, setLastFailedFiles] = useState<ProjectFile[]>([]);
  const [trackedUploadIds, setTrackedUploadIds] = useState<Set<string>>(
    new Set()
  );
  const trackedUploadIdsRef = useRef<Set<string>>(trackedUploadIds);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- keeps the latest tracked upload IDs for the in-flight status poll
  useEffect(() => {
    trackedUploadIdsRef.current = trackedUploadIds;
  }, [trackedUploadIds]);
  const [allRecentFiles, setAllRecentFiles] = useState<ProjectFile[]>([]);
  const [allCurrentProjectFiles, setAllCurrentProjectFiles] = useState<
    ProjectFile[]
  >([]);
  const [isLoadingProjectDetails, setIsLoadingProjectDetails] = useState(false);
  const [isProjectDetailsLoadFailed, setIsProjectDetailsLoadFailed] =
    useState(false);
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

  const fetchProjects = useCallback(async (): Promise<Project[]> => {
    try {
      const result = await refreshProjects();
      return result ?? [];
    } catch (err) {
      return [];
    }
  }, [refreshProjects]);

  // The project of the URL now, for a read that ends after the user moved on.
  const currentProjectIdRef = useRef(currentProjectId);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- keeps the URL project id in a ref that a finished project details read compares against
  useEffect(() => {
    currentProjectIdRef.current = currentProjectId;
  }, [currentProjectId]);

  const refreshCurrentProjectDetails = useCallback(async () => {
    if (currentProjectId) {
      const isCurrent = () => currentProjectIdRef.current === currentProjectId;
      // A caller that kept this function from a project that was left, such
      // as an upload that ends late, starts no read.
      if (!isCurrent()) return;
      setIsLoadingProjectDetails(true);
      setIsProjectDetailsLoadFailed(false);
      try {
        const details = await svcGetProjectDetails(currentProjectId);
        await fetchProjects();
        // Another project's read owns the details and the loading state now.
        if (!isCurrent()) return;
        setCurrentProjectDetails(details);
        setAllCurrentProjectFiles(details.files || []);
        if (projectToUploadFilesMapRef.current.has(currentProjectId)) {
          setAllCurrentProjectFiles((prev) => [
            ...prev,
            ...(projectToUploadFilesMapRef.current.get(currentProjectId) || []),
          ]);
        }
      } catch (error) {
        if (isCurrent()) setIsProjectDetailsLoadFailed(true);
        throw error;
      } finally {
        if (isCurrent()) setIsLoadingProjectDetails(false);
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
      // This also reads the project list again, which holds the instructions
      // that the project's page shows while its details load.
      await refreshCurrentProjectDetails();
    },
    [currentProjectId, refreshCurrentProjectDetails]
  );

  const createProject = useCallback(
    async (name: string): Promise<Project> => {
      try {
        const project: Project = await svcCreateProject(name);
        appPositionRef.current.openProject(project.id);
        // Refresh list to keep order consistent with backend
        await fetchProjects();
        return project;
      } catch (err) {
        const message =
          err instanceof Error ? err.message : "Failed to create project";
        throw err;
      }
    },
    [fetchProjects]
  );

  const renameProject = useCallback(
    async (projectId: number, name: string): Promise<Project> => {
      if (currentProjectId === projectId) {
        setCurrentProjectDetails((prev) =>
          prev ? { ...prev, project: { ...prev.project, name } } : prev
        );
      }

      try {
        const updated = await svcRenameProject(projectId, name);
        await fetchProjects();
        if (currentProjectId === projectId) {
          await refreshCurrentProjectDetails();
        }
        return updated;
      } catch (err) {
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
        appPositionRef.current.openNewSession();
      }
    },
    [fetchProjects, currentProjectId, projectToUploadFilesMapRef]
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
      setAllRecentFiles((prev) =>
        prev.filter((f) => !f.temp_id || !optimisticTempIds.has(f.temp_id))
      );

      setCurrentMessageFiles((prev) =>
        prev.filter((f) => !f.temp_id || !optimisticTempIds.has(f.temp_id))
      );

      if (projectId) {
        setAllCurrentProjectFiles((prev) =>
          prev.filter((f) => !f.temp_id || !optimisticTempIds.has(f.temp_id))
        );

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

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- keeps the latest attached files for the in-flight upload status poll
  useEffect(() => {
    currentMessageFilesRef.current = currentMessageFiles;
  }, [currentMessageFiles]);

  // Files attached from recents or a project can still be processing; poll
  // them too so their status does not stay pending. Each attach registers
  // once, so a file the server stops reporting is not re-polled forever.
  const autoTrackedIdsRef = useRef<Set<string>>(new Set());
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- registers newly attached pending files with the upload status poller
  useEffect(() => {
    const attachedIds = new Set(currentMessageFiles.map((f) => f.id));
    autoTrackedIdsRef.current.forEach((id) => {
      if (!attachedIds.has(id)) autoTrackedIdsRef.current.delete(id);
    });
    // A completed file has no status left to poll, and a sent message's file
    // may have no user file id to poll with.
    const toTrack = currentMessageFiles
      .filter(
        (f) =>
          f.status !== UserFileStatus.UPLOADING &&
          isFilePending(f.status) &&
          !autoTrackedIdsRef.current.has(f.id)
      )
      .map((f) => f.id);
    if (toTrack.length === 0) return;
    toTrack.forEach((id) => autoTrackedIdsRef.current.add(id));
    setTrackedUploadIds((prev) => {
      if (toTrack.every((id) => prev.has(id))) return prev;
      const next = new Set(prev);
      toTrack.forEach((id) => next.add(id));
      return next;
    });
  }, [currentMessageFiles]);

  // Sync SWR-fetched recent files into local state. On first arrival, seed
  // allRecentFiles as well. Subsequent updates only touch recentFiles so the
  // merge effect below can non-destructively apply them to allRecentFiles.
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

  // Both updates keep a list that does not change: a new, equal list would
  // render every reader of this context again.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- merges the latest server file statuses into the recent list with optimistic uploads
  useEffect(() => {
    setAllRecentFiles((prev) => {
      let changed = false;
      const next = prev.map((f) => {
        const newFile = recentFiles.find((f2) => f2.id === f.id);
        if (!newFile || newFile === f) return f;
        changed = true;
        return { ...f, ...newFile };
      });
      return changed ? next : prev;
    });
  }, [recentFiles]);

  const [detailsProjectId, setDetailsProjectId] = useState(currentProjectId);
  if (!Object.is(detailsProjectId, currentProjectId)) {
    setDetailsProjectId(currentProjectId);
    setCurrentProjectDetails(null);
    setAllCurrentProjectFiles((prev) => (prev.length === 0 ? prev : []));
    setIsProjectDetailsLoadFailed(false);
    // A read for the project that was left does not end the loading state.
    if (currentProjectId === null) setIsLoadingProjectDetails(false);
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
      const ids = Array.from(trackedUploadIdsRef.current);
      try {
        if (ids.length === 0) return;
        const statuses = await svcGetUserFileStatuses(ids);
        if (!statuses) return;
        const requestedIds = new Set(ids);
        const statusById = new Map(statuses.map((f) => [f.id, f]));

        // Newly-failed detection uses the last committed snapshot.
        // setLastFailedFiles (it drives the failure toast downstream) must
        // stay outside the state updater.
        const currentMessageFilesSnapshot = currentMessageFilesRef.current;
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
          Array.from(trackedUploadIdsRef.current).filter(
            (id) => !finishedIds.has(id)
          )
        );
        setTrackedUploadIds((prev) => {
          if (!Array.from(prev).some((id) => finishedIds.has(id))) return prev;
          return new Set(Array.from(prev).filter((id) => !finishedIds.has(id)));
        });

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

  // Only the URL's project owns the details.
  const shownProjectDetails =
    currentProjectDetails?.project.id === currentProjectId
      ? currentProjectDetails
      : null;

  const value: ProjectsContextType = useMemo(
    () => ({
      projects,
      recentFiles,
      currentProjectDetails: shownProjectDetails,
      currentProjectId,
      currentMessageFiles,
      allRecentFiles,
      allCurrentProjectFiles,
      isLoadingProjectDetails,
      isProjectDetailsRetained: false,
      isProjectDetailsLoadFailed,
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
        // The list is empty while the details load again, and the page then
        // shows the last list: a file of that list is removed all the same.
        const file = allCurrentProjectFiles.find((f) => f.id === fileId);
        setAllCurrentProjectFiles((prev) =>
          prev.filter((f) => f.id !== fileId)
        );
        svcUnlinkFileFromProject(projectId, fileId).then(async (result) => {
          if (result.ok) {
            if (currentProjectId === projectId) {
              await refreshCurrentProjectDetails();
            }
            await refreshRecentFiles();
          } else {
            if (file && currentProjectId === projectId) {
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
      shownProjectDetails,
      currentProjectId,
      currentMessageFiles,
      allRecentFiles,
      allCurrentProjectFiles,
      isLoadingProjectDetails,
      isProjectDetailsLoadFailed,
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

interface LastProjectProps {
  /** The page shows a project. */
  current: boolean;
  children: ReactNode;
}

/**
 * Gives a project's page the project it showed last while the provider has
 * none for it. The current project goes with the app's URL, so without this
 * the page is empty while it leaves, before its exit plays. The page is also
 * empty when it comes back from another page: it shows at once, and the
 * provider gets the project, and loads its details again, a moment later.
 */
export function LastProject({ current, children }: LastProjectProps) {
  const projects = useProjectsContext();
  const [last, setLast] = useState(projects);
  // A read that failed has no details to wait for: the page shows the
  // provider's state, as it does on a first load that fails.
  const reloads =
    projects.currentProjectId === last.currentProjectId &&
    !projects.currentProjectDetails &&
    !projects.isProjectDetailsLoadFailed &&
    !!last.currentProjectDetails;
  const live = current && projects.currentProjectId !== null && !reloads;
  // Files of the last list that the user removed during the reload.
  const [removedFileIds, setRemovedFileIds] = useState<ReadonlySet<string>>(
    () => new Set()
  );
  if (live && last !== projects) {
    setLast(projects);
    if (removedFileIds.size > 0) setRemovedFileIds(new Set());
  }
  // Only the details and the files are the last ones. The actions and the
  // rest are the provider's, and a file that an action adds during the
  // reload shows at once.
  const retained = useMemo(() => {
    const lastFiles = last.allCurrentProjectFiles.filter(
      (f) => !removedFileIds.has(f.id)
    );
    // A removed file that the user adds again is a live file, so it shows.
    const lastFileIds = new Set(lastFiles.map((f) => f.id));
    return {
      ...projects,
      currentProjectDetails: last.currentProjectDetails,
      allCurrentProjectFiles: [
        ...lastFiles,
        ...projects.allCurrentProjectFiles.filter(
          (f) => !lastFileIds.has(f.id)
        ),
      ],
      unlinkFileFromProject: async (projectId: number, fileId: string) => {
        setRemovedFileIds((prev) => new Set(prev).add(fileId));
        await projects.unlinkFileFromProject(projectId, fileId);
      },
      isProjectDetailsRetained: true,
    };
  }, [projects, last, removedFileIds]);
  return (
    <ProjectsContext.Provider
      value={live ? projects : reloads ? retained : last}
    >
      {children}
    </ProjectsContext.Provider>
  );
}
