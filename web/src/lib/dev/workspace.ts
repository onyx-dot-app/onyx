import { startTransition, useCallback, useRef, useState } from "react";
import useSWR from "swr";
import type {
  DemoCommand,
  WorkspaceSeedRequest,
  WorkspaceSeedState,
} from "@onyx-ai/shared/api";
import { errorHandlingFetcher, errorHandlingFetchWith } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";

export type WorkspaceCommand = Omit<DemoCommand, "revision">;

export function useWorkspace(userId: string | undefined) {
  const { data, mutate, isLoading } = useSWR<WorkspaceSeedState>(
    userId ? [SWR_KEYS.devWorkspace, userId] : null,
    () => errorHandlingFetcher(SWR_KEYS.devWorkspace),
    { shouldRetryOnError: false, revalidateOnFocus: false }
  );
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
            body: JSON.stringify(
              "id" in body
                ? { ...body, revision: data?.revision ?? null }
                : body
            ),
          }
        );
        let update: Promise<WorkspaceSeedState | undefined> | undefined;
        startTransition(() => {
          beforeCommit?.(next);
          update = mutate(next, { revalidate: false });
        });
        await update;
      } finally {
        pending.current = false;
        setSaving(false);
      }
    },
    [mutate, data?.revision]
  );
  return { data, change, saving, isLoading };
}
