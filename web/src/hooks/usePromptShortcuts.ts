"use client";

import useSWR from "swr";
import { InputPrompt } from "@/app/app/types";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";

const NO_PROMPT_SHORTCUTS: InputPrompt[] = [];

export default function usePromptShortcuts() {
  const { data, error, isLoading, mutate } = useSWR<InputPrompt[]>(
    SWR_KEYS.promptShortcuts,
    errorHandlingFetcher,
    {
      revalidateOnFocus: false,
      revalidateIfStale: false,
      dedupingInterval: 60000,
    }
  );

  const promptShortcuts = data ?? NO_PROMPT_SHORTCUTS;
  const userPromptShortcuts = promptShortcuts.filter((p) => !p.is_public);
  const activePromptShortcuts = promptShortcuts.filter((p) => p.active);

  return {
    promptShortcuts,
    userPromptShortcuts,
    activePromptShortcuts,
    isLoading,
    error,
    refresh: mutate,
  };
}
