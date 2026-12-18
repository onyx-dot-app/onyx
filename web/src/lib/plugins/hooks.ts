"use client";

import { useCatalogExample } from "@/lib/dev/useCatalogDetail";
import useSWR from "swr";
import { useTranslations } from "next-intl";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import type { Skill } from "@/lib/skills/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import { pluginUnsupported } from "@/lib/plugins/support";
import type { PluginDetail } from "@/lib/plugins/types";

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

/** The parts of a plugin that Onyx does not use, as the plugin's Overview
 * and its row's Partly supported tooltip list them. */
export function useUnsupportedParts(): (plugin: PluginDetail) => string[] {
  const t = useTranslations("plugins.member.detail.overview");
  const unusedCopy = useTranslations("plugins.upload.unusedParts");
  return (plugin) => {
    const unsupported = pluginUnsupported(plugin);
    return [
      ...unsupported.parts.map((part) => unusedCopy(part)),
      ...(unsupported.localServers > 0
        ? [t("localServers", { count: unsupported.localServers })]
        : []),
      ...(unsupported.remoteServers > 0
        ? [t("remoteServers", { count: unsupported.remoteServers })]
        : []),
      ...(unsupported.skippedHooks > 0
        ? [t("skippedHooks", { count: unsupported.skippedHooks })]
        : []),
    ];
  };
}
