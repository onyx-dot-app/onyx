"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useTranslations } from "next-intl";
import { fetchErrorDetail } from "@/lib/fetcher";
import {
  revalidateLibrary,
  uploadLibraryFile,
  uploadNewVersion,
} from "@/lib/library/api";
import {
  isLibraryJunkFile,
  LIBRARY_UPLOAD_CONCURRENCY,
  staleVersionOf,
} from "@/lib/library/constants";
import type { LibraryFileView, OnConflict } from "@/lib/library/types";
import {
  isUploadCancelled,
  type UploadProgressOptions,
} from "@/lib/upload/postWithProgress";
import NameClashModal, {
  type NameClashChoice,
} from "@/sections/library/NameClashModal";
import {
  isUploadOpen,
  isUploadSettled,
  type UploadRow,
  type UploadRowState,
} from "@/sections/library/types";
import UploadTray, {
  UPLOAD_TRAY_HEIGHT_VAR,
} from "@/sections/library/UploadTray";

/** What the request of a row needs; kept out of React state. */
interface UploadJob {
  file: File;
  folderId: string;
  batchId: string;
  onConflict: OnConflict;
  /** Replace: the clashing file and the version the user saw. */
  replace: { fileId: string; expectedVersion: number } | null;
  controller: AbortController | null;
}

export interface LibraryUploads {
  /** Uploads `files` into the folder, one request per file. */
  upload: (folderId: string, files: File[]) => void;
}

const LibraryUploadsContext = createContext<LibraryUploads | null>(null);

// Whether the upload tray shows at the bottom of the page.
const UploadTrayOpenContext = createContext(false);

// The tray's bottom offset and the gap above it, in px.
const TRAY_CLEARANCE = 96;
const REFRESH_DELAY_MS = 300;

/**
 * Room under a Library list while the upload tray is open, so the tray does
 * not cover the table pager.
 */
export function UploadTraySpacer() {
  const open = useContext(UploadTrayOpenContext);
  if (!open) return null;
  return (
    <div
      aria-hidden
      data-testid="library-upload-tray-spacer"
      style={{
        height: `calc(var(${UPLOAD_TRAY_HEIGHT_VAR}, 0px) + ${TRAY_CLEARANCE}px)`,
      }}
    />
  );
}

export function useLibraryUploads(): LibraryUploads {
  const context = useContext(LibraryUploadsContext);
  if (!context) {
    throw new Error(
      "useLibraryUploads must be used within LibraryUploadsProvider"
    );
  }
  return context;
}

interface LibraryUploadsProviderProps {
  children: ReactNode;
}

/**
 * The Library upload queue, with its tray and name-clash dialog. It lives in
 * the app shell (`layouts/chromes/AppShell.tsx`), so uploads stay visible on
 * every page.
 */
export function LibraryUploadsProvider({
  children,
}: LibraryUploadsProviderProps) {
  const t = useTranslations("library.upload");
  const [rows, setRows] = useState<UploadRow[]>([]);
  const jobs = useRef(new Map<string, UploadJob>());
  const waiting = useRef<string[]>([]);
  const active = useRef(0);
  // An "apply to all" choice for the rest of a batch's clashes.
  const batchChoices = useRef(new Map<string, NameClashChoice>());

  const setState = useCallback((id: string, state: UploadRowState) => {
    setRows((current) =>
      current.map((row) => (row.id === id ? { ...row, state } : row))
    );
  }, []);

  const pumpRef = useRef<() => void>(() => {});

  // Uploads that end close together refresh the Library lists once.
  const refreshIds = useRef(new Set<string>());
  const refreshTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const refreshSoon = useCallback((fileId?: string) => {
    if (fileId) refreshIds.current.add(fileId);
    if (refreshTimer.current !== null) return;
    refreshTimer.current = setTimeout(() => {
      refreshTimer.current = null;
      const ids = [...refreshIds.current];
      refreshIds.current.clear();
      void revalidateLibrary(ids);
    }, REFRESH_DELAY_MS);
  }, []);
  // The app shell can unmount this (the Required integrations page). Nothing
  // then shows an upload, cancels it or asks about a clash, so all stop.
  useEffect(() => {
    const allJobs = jobs.current;
    return () => {
      if (refreshTimer.current !== null) clearTimeout(refreshTimer.current);
      waiting.current = [];
      pumpRef.current = () => {};
      for (const job of allJobs.values()) job.controller?.abort();
    };
  }, []);

  const settleClash = useCallback(
    (id: string, choice: NameClashChoice, existing: LibraryFileView) => {
      const job = jobs.current.get(id);
      if (!job) return;
      if (choice === "cancel") {
        jobs.current.delete(id);
        setState(id, { kind: "cancelled" });
        return;
      }
      // Replace adds a version to the file the user saw, so a change made
      // since then gives a stale version error, which asks again.
      job.replace =
        choice === "replace"
          ? { fileId: existing.id, expectedVersion: existing.newest_version }
          : null;
      job.onConflict = choice;
      setState(id, { kind: "queued" });
      waiting.current.push(id);
      pumpRef.current();
    },
    [setState]
  );

  const run = useCallback(
    async (id: string, job: UploadJob) => {
      const controller = new AbortController();
      job.controller = controller;
      setState(id, { kind: "uploading", progress: 0 });
      let next: UploadRowState;
      try {
        const options: UploadProgressOptions = {
          signal: controller.signal,
          onProgress: (progress) =>
            setState(id, { kind: "uploading", progress }),
        };
        const outcome = job.replace
          ? await uploadNewVersion(
              job.replace.fileId,
              job.file,
              job.replace.expectedVersion,
              options
            )
          : await uploadLibraryFile(
              job.folderId,
              job.file,
              job.onConflict,
              options
            );
        switch (outcome.status) {
          case "uploaded":
            next = {
              kind: "uploaded",
              file: outcome.file,
              replaced: job.replace !== null,
            };
            refreshSoon(outcome.file.id);
            break;
          case "name_taken":
            next = {
              kind: "asking",
              existing: outcome.existing,
              changed: false,
            };
            break;
          case "rejected":
            next = { kind: "rejected", reason: outcome.reason };
            break;
        }
      } catch (error) {
        const stale = staleVersionOf(error);
        if (stale) {
          // Ask Replace / Keep both again, about the new version.
          next = {
            kind: "asking",
            existing: stale.current,
            changed: true,
            newest: stale.newest,
          };
          refreshSoon(stale.current.id);
        } else if (isUploadCancelled(error)) {
          next = { kind: "cancelled" };
          // The server can still save a file whose body was fully sent.
          refreshSoon(job.replace?.fileId);
        } else {
          next = {
            kind: "failed",
            message: fetchErrorDetail(error) ?? t("failed"),
          };
        }
      }
      job.controller = null;
      active.current -= 1;
      const batchChoice = batchChoices.current.get(job.batchId);
      // A change since the user chose always asks again.
      if (next.kind === "asking" && !next.changed && batchChoice) {
        settleClash(id, batchChoice, next.existing);
      } else {
        if (next.kind !== "asking") jobs.current.delete(id);
        setState(id, next);
      }
      pumpRef.current();
    },
    [setState, settleClash, refreshSoon, t]
  );

  useEffect(() => {
    pumpRef.current = () => {
      while (
        active.current < LIBRARY_UPLOAD_CONCURRENCY &&
        waiting.current.length > 0
      ) {
        const id = waiting.current.shift();
        const job = id ? jobs.current.get(id) : undefined;
        if (!id || !job) continue;
        active.current += 1;
        void run(id, job);
      }
    };
  }, [run]);

  const upload = useCallback((folderId: string, files: File[]) => {
    const batchId = crypto.randomUUID();
    const added: UploadRow[] = files
      .filter((file) => !isLibraryJunkFile(file.name))
      .map((file) => {
        const id = crypto.randomUUID();
        jobs.current.set(id, {
          file,
          folderId,
          batchId,
          onConflict: "ask",
          replace: null,
          controller: null,
        });
        waiting.current.push(id);
        return { id, name: file.name, batchId, state: { kind: "queued" } };
      });
    if (added.length === 0) return;
    setRows((current) => [...current, ...added]);
    pumpRef.current();
  }, []);

  const cancel = useCallback(
    (id: string) => {
      const job = jobs.current.get(id);
      if (!job) return;
      if (job.controller) {
        job.controller.abort();
        return;
      }
      waiting.current = waiting.current.filter((queued) => queued !== id);
      jobs.current.delete(id);
      setState(id, { kind: "cancelled" });
    },
    [setState]
  );

  const clearSettled = useCallback(() => {
    setRows((current) => current.filter((row) => !isUploadSettled(row.state)));
  }, []);

  // One clash at a time, in upload order.
  const clash = rows.find((row) => row.state.kind === "asking");
  // "Apply to all" shows while other files of the batch may still clash.
  const batchHasOthers =
    clash !== undefined &&
    rows.some(
      (row) =>
        row.id !== clash.id &&
        row.batchId === clash.batchId &&
        isUploadOpen(row.state)
    );

  function resolveClash(choice: NameClashChoice, applyToAll: boolean) {
    if (!clash || clash.state.kind !== "asking") return;
    if (!applyToAll) {
      settleClash(clash.id, choice, clash.state.existing);
      return;
    }
    batchChoices.current.set(clash.batchId, choice);
    for (const row of rows) {
      if (
        row.state.kind === "asking" &&
        !row.state.changed &&
        row.batchId === clash.batchId
      )
        settleClash(row.id, choice, row.state.existing);
    }
  }

  const value = useMemo<LibraryUploads>(() => ({ upload }), [upload]);

  // Leaving the page drops the uploads that have not ended.
  const busy = rows.some((row) => isUploadOpen(row.state));
  useEffect(() => {
    if (!busy) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [busy]);

  return (
    <LibraryUploadsContext.Provider value={value}>
      <UploadTrayOpenContext.Provider value={rows.length > 0}>
        {children}
      </UploadTrayOpenContext.Provider>
      <UploadTray rows={rows} onCancel={cancel} onClose={clearSettled} />
      {clash && clash.state.kind === "asking" && (
        <NameClashModal
          key={clash.id}
          name={clash.name}
          changedVersion={
            clash.state.changed ? clash.state.existing.newest_version : null
          }
          changedBy={clash.state.changed ? clash.state.newest : null}
          showApplyToAll={batchHasOthers && !clash.state.changed}
          onChoose={resolveClash}
        />
      )}
    </LibraryUploadsContext.Provider>
  );
}
