"use client";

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
  const { data, error, isLoading, mutate } = useSWR<Skill, Error>(
    pluginId ? SWR_KEYS.userSkill(pluginId) : null,
    errorHandlingFetcher,
    { fallbackData: fallback }
  );
  return { data, error, isLoading, refresh: mutate };
}
