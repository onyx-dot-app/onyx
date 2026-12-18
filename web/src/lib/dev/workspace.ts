import { startTransition, useCallback, useRef, useState } from "react";
import useSWR from "swr";
import type {
  DemoTransition,
  WorkspaceSeedRequest,
  WorkspaceSeedState,
} from "@onyx-ai/shared/api";
import { errorHandlingFetcher, errorHandlingFetchWith } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";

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
      body: WorkspaceSeedRequest | DemoTransition,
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
            body: JSON.stringify(body),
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
    [mutate]
  );
  return { data, change, saving, isLoading };
}
