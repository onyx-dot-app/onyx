"use client";
import { pendingExample, useSeedRows, useSeeds } from "@/lib/dev/hooks";

import { useMemo } from "react";
import useSWR from "swr";
import { SWR_KEYS } from "@/lib/swr-keys";
import { errorHandlingFetcher } from "@/lib/fetcher";
import type { SkillsList } from "@/lib/skills/types";

export default function useUserSkills(enabled = true, detailId?: string) {
  const { data, error, isLoading, isValidating, mutate } = useSWR<
    SkillsList,
    Error
  >(enabled ? SWR_KEYS.userSkills : null, errorHandlingFetcher);

  const seeds = useSeeds();
  const standalone = useSeedRows(
    data?.customs,
    enabled ? seeds.skills : undefined
  );
  const customs = useSeedRows(standalone, enabled ? seeds.plugins : undefined);
  const merged = useMemo(
    () =>
      data && customs && customs !== data.customs ? { ...data, customs } : data,
    [data, customs]
  );
  return {
    data: merged,
    error,
    isLoading,
    isValidating,
    refresh: mutate,
    ...pendingExample(seeds, detailId),
  };
}
