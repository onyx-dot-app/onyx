"use client";

import { useCatalogExample } from "@/lib/dev/useCatalogDetail";
import useSWR from "swr";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import type { Skill } from "@/lib/skills/types";
import { SWR_KEYS } from "@/lib/swr-keys";

/** The user holds create:plugins, also for their groups only. */
export function useCanCreatePlugins(): boolean {
  const { isGlobalHolder, isScopedManager } = usePermissionAuthority(
    Permission.CREATE_PLUGINS
  );
  return isGlobalHolder || isScopedManager;
}

export function usePluginDetail(pluginId: string | null, fallback?: Skill) {
  const example = useCatalogExample(pluginId);
  const { data, error, isLoading, mutate } = useSWR<Skill, Error>(
    pluginId && !example ? SWR_KEYS.userSkill(pluginId) : null,
    errorHandlingFetcher,
    { fallbackData: fallback }
  );
  return { data: example ?? data, error, isLoading, refresh: mutate };
}
