import useSWR from "swr";
import { useMemo } from "react";
import type { PluginActivityEvent } from "@onyx-ai/shared/api";
import { errorHandlingFetcher } from "@/lib/fetcher";
import type { SkillVersion } from "@/lib/skills/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import { catalogHistory } from "./catalogSimulation";
import { useSeeds } from "./hooks";

export function useCatalogExample(id: string | null) {
  const { skills, plugins } = useSeeds();
  return (
    plugins?.find((row) => row.id === id) ??
    skills?.find((row) => row.id === id)
  );
}

function useHistory(id: string | null) {
  const example = useCatalogExample(id);
  return useMemo(() => example && catalogHistory(example), [example]);
}

export function useSkillVersions(id: string | null) {
  const history = useHistory(id);
  return useSWR<SkillVersion[], Error>(
    id && !history ? SWR_KEYS.pluginVersions(id) : null,
    errorHandlingFetcher,
    { fallbackData: history?.versions }
  );
}

export function usePluginActivity(id: string) {
  const history = useHistory(id);
  return useSWR<PluginActivityEvent[], Error>(
    history ? null : SWR_KEYS.pluginActivity(id),
    errorHandlingFetcher,
    { fallbackData: history?.events }
  );
}
