/**
 * Source of truth for file DATA + the upload lifecycle (tasks + progress). Each file is one record
 * keyed by a stable clientId — a temp id for a fresh upload, the server id otherwise — that never
 * re-keys, so id references survive the temp→server swap (`serverIdToClientId` maps a server id back
 * to its record). It owns NO membership: "which files are in project 7 / recent" lives with each
 * surface, which holds the ids and reads records from here. A task marks one in-flight upload,
 * cleared once its file lands in the list of the surface that started it.
 */
import { create } from "zustand";
import { useShallow } from "zustand/react/shallow";

import { UserFileStatus, type ProjectFile } from "@/chat/contracts/projects";

export type UploadTarget =
  { kind: "draft"; draftKey: string } | { kind: "project"; projectId: number };

function sameTarget(a: UploadTarget, b: UploadTarget): boolean {
  if (a.kind === "draft" && b.kind === "draft")
    return a.draftKey === b.draftKey;
  if (a.kind === "project" && b.kind === "project")
    return a.projectId === b.projectId;
  return false;
}

export type TaskStatus = "uploading" | "succeeded";

export interface FileRecord {
  clientId: string;
  file: ProjectFile;
}

export interface UploadTask {
  taskId: string;
  clientId: string;
  target: UploadTarget;
  epoch: number;
  status: TaskStatus;
}

interface UserFileState {
  filesById: Record<string, FileRecord>;
  serverIdToClientId: Record<string, string>;
  tasksById: Record<string, UploadTask>;
  progressById: Record<string, number>;
  epochCounter: number;

  beginUpload: (target: UploadTarget, records: FileRecord[]) => number;
  setProgress: (taskId: string, epoch: number, progress: number) => void;
  reconcile: (serverFiles: ProjectFile[], epoch?: number) => void;
  registerExisting: (file: ProjectFile) => string;
  upsert: (files: ProjectFile[], clearTasksForTarget?: UploadTarget) => void;
  removeFile: (clientId: string, target: UploadTarget) => void;
  reset: () => void;
}

const cancelHandles = new Map<string, () => void>();
export function setUploadCancel(taskId: string, cancel: () => void): void {
  cancelHandles.set(taskId, cancel);
}

function findClientIdByServerId(
  filesById: Record<string, FileRecord>,
  serverId: string,
): string | undefined {
  for (const record of Object.values(filesById)) {
    if (record.file.id === serverId) return record.clientId;
  }
  return undefined;
}

function clearedTasks(
  state: UserFileState,
  clientIds: string[],
  target: UploadTarget,
): Partial<UserFileState> {
  let tasksById = state.tasksById;
  let progressById = state.progressById;
  for (const id of clientIds) {
    const task = tasksById[id];
    if (task?.status === "succeeded" && sameTarget(task.target, target)) {
      if (tasksById === state.tasksById) tasksById = { ...state.tasksById };
      if (progressById === state.progressById)
        progressById = { ...state.progressById };
      delete tasksById[id];
      delete progressById[id];
    }
  }
  return tasksById === state.tasksById ? {} : { tasksById, progressById };
}

export const useUserFileStore = create<UserFileState>((set, get) => ({
  filesById: {},
  serverIdToClientId: {},
  tasksById: {},
  progressById: {},
  epochCounter: 0,

  beginUpload: (target, records) => {
    const epoch = get().epochCounter + 1;
    set((state) => {
      const filesById = { ...state.filesById };
      const tasksById = { ...state.tasksById };
      for (const record of records) {
        filesById[record.clientId] = record;
        tasksById[record.clientId] = {
          taskId: record.clientId,
          clientId: record.clientId,
          target,
          epoch,
          status: "uploading",
        };
      }
      return { epochCounter: epoch, filesById, tasksById };
    });
    return epoch;
  },

  setProgress: (taskId, epoch, progress) =>
    set((state) => {
      const task = state.tasksById[taskId];
      if (!task || task.epoch !== epoch) return {};
      return { progressById: { ...state.progressById, [taskId]: progress } };
    }),

  reconcile: (serverFiles, epoch) =>
    set((state) => {
      const filesById = { ...state.filesById };
      const tasksById = { ...state.tasksById };
      const serverIdToClientId = { ...state.serverIdToClientId };
      let changed = false;
      for (const server of serverFiles) {
        const clientId =
          server.temp_id != null && filesById[server.temp_id]
            ? server.temp_id
            : (serverIdToClientId[server.id] ??
              findClientIdByServerId(filesById, server.id));
        if (clientId == null || !filesById[clientId]) continue;
        const record = filesById[clientId];
        const task = tasksById[clientId];
        if (epoch != null && task && task.epoch !== epoch) continue;
        filesById[clientId] = {
          ...record,
          file: { ...record.file, ...server },
        };
        serverIdToClientId[server.id] = clientId;
        changed = true;
        if (
          task &&
          task.status === "uploading" &&
          String(server.status).toUpperCase() !== UserFileStatus.UPLOADING
        ) {
          tasksById[clientId] = { ...task, status: "succeeded" };
          cancelHandles.delete(clientId);
        }
      }
      return changed ? { filesById, tasksById, serverIdToClientId } : {};
    }),

  registerExisting: (file) => {
    const state = get();
    const existing =
      state.serverIdToClientId[file.id] ??
      findClientIdByServerId(state.filesById, file.id);
    if (existing != null && state.filesById[existing]) return existing;
    set((s) => ({
      filesById: { ...s.filesById, [file.id]: { clientId: file.id, file } },
      serverIdToClientId: { ...s.serverIdToClientId, [file.id]: file.id },
    }));
    return file.id;
  },

  upsert: (files, clearTasksForTarget) =>
    set((state) => {
      const filesById = { ...state.filesById };
      const serverIdToClientId = { ...state.serverIdToClientId };
      const clientIds: string[] = [];
      for (const server of files) {
        const clientId =
          serverIdToClientId[server.id] ??
          findClientIdByServerId(filesById, server.id) ??
          server.id;
        const prev = filesById[clientId];
        filesById[clientId] = prev
          ? { ...prev, file: { ...prev.file, ...server } }
          : { clientId, file: server };
        serverIdToClientId[server.id] = clientId;
        clientIds.push(clientId);
      }
      return {
        filesById,
        serverIdToClientId,
        ...(clearTasksForTarget
          ? clearedTasks(state, clientIds, clearTasksForTarget)
          : {}),
      };
    }),

  removeFile: (clientId, target) => {
    const task = get().tasksById[clientId];
    if (task && !sameTarget(task.target, target)) return;
    cancelHandles.get(clientId)?.();
    cancelHandles.delete(clientId);
    set((state) => {
      const record = state.filesById[clientId];
      if (!record && !state.tasksById[clientId]) return {};
      const filesById = { ...state.filesById };
      const tasksById = { ...state.tasksById };
      const progressById = { ...state.progressById };
      const serverIdToClientId = { ...state.serverIdToClientId };
      if (record) delete serverIdToClientId[record.file.id];
      delete filesById[clientId];
      delete tasksById[clientId];
      delete progressById[clientId];
      return { filesById, tasksById, progressById, serverIdToClientId };
    });
  },

  reset: () => {
    cancelHandles.forEach((cancel) => cancel());
    cancelHandles.clear();
    set({
      filesById: {},
      serverIdToClientId: {},
      tasksById: {},
      progressById: {},
      epochCounter: 0,
    });
  },
}));

export const EMPTY_IDS: readonly string[] = Object.freeze([]);
export const EMPTY_FILES: readonly ProjectFile[] = Object.freeze([]);

export const useUploadProgress = (clientId: string): number =>
  useUserFileStore((state) => state.progressById[clientId] ?? 0);

export const useFilesByIds = (ids: readonly string[]): ProjectFile[] =>
  useUserFileStore(
    useShallow((state) =>
      ids
        .map((id) => state.filesById[id]?.file)
        .filter((file): file is ProjectFile => file != null),
    ),
  );

export const useLiveFiles = (files: readonly ProjectFile[]): ProjectFile[] =>
  useUserFileStore(
    useShallow((state) =>
      files.map((file) => {
        const clientId = state.serverIdToClientId[file.id];
        return (clientId ? state.filesById[clientId]?.file : undefined) ?? file;
      }),
    ),
  );
