import {
  startTransition,
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";
import useSWR from "swr";
import type {
  DemoCommand,
  WorkspaceSeedRequest,
  WorkspaceSeedState,
} from "@onyx-ai/shared/api";
import {
  FetchError,
  isAuthStatusError,
  isNotFoundError,
  errorHandlingFetcher,
  errorHandlingFetchWith,
} from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";

export type WorkspaceCommand = Omit<DemoCommand, "revision">;

export function useWorkspace(userId: string | undefined) {
  const {
    data: cached,
    mutate,
    isLoading,
    error,
    isValidating,
  } = useSWR<WorkspaceSeedState>(
    userId ? [SWR_KEYS.devWorkspace, userId] : null,
    () => errorHandlingFetcher(SWR_KEYS.devWorkspace),
    {
      shouldRetryOnError: false,
      revalidateOnFocus: false,
    }
  );
  const unavailable = isAuthStatusError(error) || isNotFoundError(error);
  const data = unavailable ? undefined : cached;
  // A cold SWR cache has no deadline. Arm the timer when the schedule arrives.
  const nextRun = Math.min(
    ...(data?.automations ?? []).flatMap((task) =>
      task.next_run_at ? [Date.parse(task.next_run_at)] : []
    )
  );
  useEffect(() => {
    if (error || !Number.isFinite(nextRun)) return;
    const timer = window.setTimeout(
      () => {
        void mutate();
      },
      Math.max(30_000, nextRun - Date.now())
    );
    return () => window.clearTimeout(timer);
  }, [nextRun, error, mutate]);
  const revision = data?.revision ?? null;
  const pending = useRef(false);
  const [saving, setSaving] = useState(false);
  const change = useCallback(
    async (
      body: WorkspaceSeedRequest | WorkspaceCommand,
      beforeCommit?: (next: WorkspaceSeedState) => void
    ) => {
      if (pending.current)
        throw new Error("A demo change is already in progress.");
      pending.current = true;
      setSaving(true);
      try {
        const next = await errorHandlingFetchWith<WorkspaceSeedState>(
          SWR_KEYS.devWorkspace,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify("id" in body ? { ...body, revision } : body),
          }
        );
        let update: Promise<WorkspaceSeedState | undefined> | undefined;
        startTransition(() => {
          beforeCommit?.(next);
          update = mutate(next, { revalidate: false });
        });
        await update;
      } catch (error) {
        if (error instanceof FetchError && error.status === 409) await mutate();
        throw error;
      } finally {
        pending.current = false;
        setSaving(false);
      }
    },
    [mutate, revision]
  );
  return {
    data,
    change,
    saving,
    isLoading,
    failed: !!error && !unavailable,
    retry: mutate,
    isValidating,
  };
}
