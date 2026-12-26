"use client";

import { usePathname } from "@opal/navigation";
import useSWR from "swr";
import useCCPairs from "@/hooks/useCCPairs";
import { errorHandlingFetcher, isNotFoundError } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import { isAuthPath } from "@/lib/auth/paths";
import {
  ApplicationStatus,
  AppSettings,
  EnterpriseSettings,
  QueryHistoryType,
  Settings,
} from "@/lib/settings/types";
import { EE_ENABLED } from "@/lib/constants";
import { DEFAULT_LOCALE } from "@/i18n/config";

const SETTINGS_ERROR_RETRY_INTERVAL = 5_000;

export const DEFAULT_SETTINGS: Settings = {
  auto_scroll: true,
  application_status: ApplicationStatus.ACTIVE,
  gpu_enabled: false,
  maximum_chat_retention_days: null,
  notifications: [],
  needs_reindexing: false,
  anonymous_user_enabled: false,
  invite_only_enabled: false,
  deep_research_enabled: true,
  multi_model_chat_enabled: true,
  temperature_override_enabled: true,
  reasoning_override_enabled: true,
  query_history_type: QueryHistoryType.NORMAL,
  default_language: DEFAULT_LOCALE,
};

// A CE backend never registers the enterprise-settings route, so its 404
// means no enterprise settings, not an outage: no error and no retry.
const isEnterpriseSettingsMissing = isNotFoundError;

/**
 * The single settings hook. Returns a fully-derived `AppSettings` object that
 * merges core settings and enterprise settings into one consistent shape.
 *
 * Derived fields (`appName`, `vectorDbEnabled`) are pre-computed so callers
 * never have to re-derive them or fetch enterprise settings separately.
 */
// One cache-buster per enterprise settings response, shared by every caller.
// SWR hands every caller the same data object until it fetches new settings,
// so a component that mounts later (e.g. the sidebar after a page switch)
// gets the same logo URL, and the browser shows the image it already has.
const logoBusters = new WeakMap<EnterpriseSettings, number>();

function logoBusterFor(settings: EnterpriseSettings): number {
  const existing = logoBusters.get(settings);
  if (existing !== undefined) return existing;
  const buster = Date.now();
  logoBusters.set(settings, buster);
  return buster;
}

export function useSettings(): AppSettings {
  // Skip core settings on /auth/* routes: unauthenticated callers 403 there, and
  // the login shell only needs enterprise-derived `appName` (fetched below).
  const onAuthPath = isAuthPath(usePathname());

  const {
    data: rawSettings,
    error: settingsError,
    isLoading: settingsLoading,
  } = useSWR<Settings, Error>(
    onAuthPath ? null : SWR_KEYS.settings,
    errorHandlingFetcher,
    {
      revalidateOnFocus: false,
      revalidateOnReconnect: false,
      revalidateIfStale: false,
      dedupingInterval: 30_000,
      errorRetryInterval: SETTINGS_ERROR_RETRY_INTERVAL,
    }
  );

  const core = rawSettings ?? DEFAULT_SETTINGS;
  // Auth pages need branding pre-sign-in but standard web images lack the EE
  // flag, so probe the endpoint.
  const shouldFetchEnterprise =
    EE_ENABLED ||
    onAuthPath ||
    (!settingsLoading && !settingsError && core.ee_features_enabled !== false);

  const {
    data: enterprise,
    error: enterpriseError,
    isLoading: enterpriseLoading,
  } = useSWR<EnterpriseSettings, Error>(
    shouldFetchEnterprise ? SWR_KEYS.enterpriseSettings : null,
    errorHandlingFetcher,
    {
      revalidateOnFocus: false,
      revalidateOnReconnect: false,
      revalidateIfStale: false,
      dedupingInterval: 30_000,
      errorRetryInterval: SETTINGS_ERROR_RETRY_INTERVAL,
      shouldRetryOnError: (err) => !isEnterpriseSettingsMissing(err),
      // Referential equality — logo can change without JSON changing, so
      // mutate() must propagate a new reference for cache-busters.
      compare: (a, b) => a === b,
    }
  );

  // Cache-buster: the logo endpoint URL never changes, so the browser would
  // serve a cached image even after an admin uploads a new logo. A new
  // timestamp per settings response forces a re-fetch. SWR compares the data
  // by reference (compare: a===b), so a new response is a new object.
  const logoBuster = enterprise ? logoBusterFor(enterprise) : 0;

  return {
    ...core,
    enterprise: enterprise ?? null,
    appName: enterprise?.application_name?.trim() || "Onyx",
    logoUrl: enterprise?.use_custom_logo
      ? `/api/enterprise-settings/logo?v=${logoBuster}`
      : null,
    vectorDbEnabled:
      !settingsLoading && !settingsError && core.vector_db_enabled !== false,
    // SWR reports loading for the first refetch over fallback data, but the
    // page has settings to show then.
    isLoading:
      settingsLoading ||
      (shouldFetchEnterprise && enterpriseLoading && enterprise === undefined),
    error:
      settingsError ??
      (isEnterpriseSettingsMissing(enterpriseError)
        ? undefined
        : enterpriseError),
  };
}

/**
 * Returns `true` when search mode is actually usable by the current user.
 *
 * This is a cross-cutting hook: it joins `useSettings()` (two settings
 * endpoints) with connector state (`useCCPairs`). It is intentionally kept
 * separate from `useSettings()` so that the connector list fetch only fires in
 * the small number of components that actually need it.
 */
export function useIsSearchModeAvailable(): boolean {
  const { vectorDbEnabled, search_ui_enabled } = useSettings();
  const { ccPairs } = useCCPairs(vectorDbEnabled);
  return search_ui_enabled !== false && ccPairs.length > 0;
}
