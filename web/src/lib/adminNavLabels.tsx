"use client";

import { useCallback, useMemo } from "react";
import { useTranslations } from "next-intl";
import { ADMIN_ROUTES, type AdminRouteEntry } from "@/lib/admin-routes";
import { useSettings } from "@/lib/settings/hooks";
import { USAGE_TABS, parseUsageTab } from "@/lib/usage/tabs";
import { useSearchParams } from "@opal/navigation";
import { SvgPlus, SvgRefreshCw, SvgUserPlus } from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import {
  getAdminHiddenRouteId,
  getAdminNavId,
  type AdminHiddenRouteId,
  type AdminNavItemId,
} from "@/lib/admin-sidebar-utils";

// Built with literal keys so the message ids stay statically checkable.
export function useAdminNavLabels(): Record<AdminNavItemId, string> {
  const t = useTranslations("sidebar");
  return useMemo<Record<AdminNavItemId, string>>(
    () => ({
      aiProviders: t("adminNav.items.aiProviders.label"),
      languageModels: t("adminNav.items.languageModels.label"),
      webSearch: t("adminNav.items.webSearch.label"),
      chatPreferences: t("adminNav.items.chatPreferences.label"),
      llmGateway: t("adminNav.items.llmGateway.label"),
      skills: t("adminNav.items.skills.label"),
      customAnalytics: t("adminNav.items.customAnalytics.label"),
      agents: t("adminNav.items.agents.label"),
      integrations: t("adminNav.items.integrations.label"),
      plugins: t("adminNav.items.plugins.label"),
      artifacts: t("adminNav.items.artifacts.label"),
      indexingStatus: t("adminNav.items.indexingStatus.label"),
      connectors: t("adminNav.items.connectors.label"),
      documentSets: t("adminNav.items.documentSets.label"),
      indexSettings: t("adminNav.items.indexSettings.label"),
      serviceAccounts: t("adminNav.items.serviceAccounts.label"),
      slackBot: t("adminNav.items.slackBot.label"),
      discordBot: t("adminNav.items.discordBot.label"),
      hookExtensions: t("adminNav.items.hookExtensions.label"),
      users: t("adminNav.items.users.label"),
      groups: t("adminNav.items.groups.label"),
      scim: t("adminNav.items.scim.label"),
      plansAndBilling: t("adminNav.items.plansAndBilling.label"),
      appearanceAndTheming: t("adminNav.items.appearanceAndTheming.label"),
      securityAndHardening: t("adminNav.items.securityAndHardening.label"),
      ssoProviders: t("adminNav.items.ssoProviders.label"),
      usage: t("adminNav.items.usage.label"),
      spendingLimits: t("adminNav.items.spendingLimits.label"),
      queryHistory: t("adminNav.items.queryHistory.label"),
      tracing: t("adminNav.items.tracing.label"),
      exportLogs: t("adminNav.items.exportLogs.label"),
      serviceStatus: t("adminNav.items.serviceStatus.label"),
      upgradePlan: t("adminNav.items.upgradePlan.label"),
    }),
    [t]
  );
}

function useAdminHiddenRouteTitles(): Record<AdminHiddenRouteId, string> {
  const t = useTranslations("sidebar");
  return useMemo<Record<AdminHiddenRouteId, string>>(
    () => ({
      documentExplorer: t("adminNav.hiddenRoutes.documentExplorer.title"),
      documentFeedback: t("adminNav.hiddenRoutes.documentFeedback.title"),
      documentProcessing: t("adminNav.hiddenRoutes.documentProcessing.title"),
      oauthTest: t("adminNav.hiddenRoutes.oauthTest.title"),
      standardAnswers: t("adminNav.hiddenRoutes.standardAnswers.title"),
    }),
    [t]
  );
}

// Page headers reuse the sidebar's translated labels so both stay in sync
// across locales. Pages outside the sidebar carry their own title keys.
// Section stubs without a title of their own fall back to the raw title.
export function useAdminRouteTitle(): (route: AdminRouteEntry) => string {
  const labels = useAdminNavLabels();
  const hiddenTitles = useAdminHiddenRouteTitles();
  return useCallback(
    (route: AdminRouteEntry) => {
      const navId = getAdminNavId(route);
      if (navId) return labels[navId];
      const hiddenId = getAdminHiddenRouteId(route);
      return hiddenId ? hiddenTitles[hiddenId] : route.title;
    },
    [labels, hiddenTitles]
  );
}

/**
 * The frame of an admin page's header, for the loader that shows while the
 * page's route loads (`AdminChromeLoader`). Each value is the one that the
 * page gives its own `SettingsLayouts` header, so the header does not change
 * when the page comes. A page not listed has no description, a divider and
 * the default width.
 */
export interface AdminRouteFrameAction {
  label: string;
  icon?: IconFunctionComponent;
  /** @default the primary button */
  prominence?: "secondary";
}

export interface AdminRouteFrame {
  /** The page's own title, where it is not the sidebar's label. */
  title?: string;
  description?: string;
  divider: boolean;
  width?: "sm" | "lg" | "xl";
  headerWidth?: "sm";
  /** The buttons at the end of the header, as plain buttons of the page. */
  actions?: AdminRouteFrameAction[];
  /**
   * The header has the grid search field under its title, for a list of
   * this plural noun ("providers").
   */
  searchItem?: string;
  /** The header has the date range picker at its end, small and with the default range. */
  dateRange?: boolean;
  /** The contained tabs under the title, with the one that the URL selects. */
  tabs?: { value: string; items: { value: string; label: string }[] };
}

export function useAdminRouteFrame(): (
  route: AdminRouteEntry
) => AdminRouteFrame {
  const t = useTranslations("admin");
  const tCustomize = useTranslations("customize");
  const tAgents = useTranslations("agents");
  const { appName } = useSettings();
  const tab = useSearchParams().get("tab");
  return useCallback(
    (route: AdminRouteEntry): AdminRouteFrame => {
      switch (route.path) {
        case ADMIN_ROUTES.AI_PROVIDERS.path:
          return {
            description: t("languageModels.pages.aiProviders.description"),
            divider: false,
            searchItem: t("languageModels.search.item"),
          };
        case ADMIN_ROUTES.LLM_MODELS.path:
          return {
            description: t("languageModels.pages.defaultModels.description", {
              appName,
            }),
            divider: true,
          };
        case ADMIN_ROUTES.WEB_SEARCH.path:
          return {
            description: t("webSearch.header.description"),
            divider: true,
          };
        case ADMIN_ROUTES.CHAT_PREFERENCES.path:
          return {
            description: t("chatPreferences.header.description"),
            divider: true,
          };
        case ADMIN_ROUTES.ARTIFACTS.path:
          return {
            description: t("hostedPages.page.description"),
            divider: true,
          };
        case ADMIN_ROUTES.LLM_GATEWAY.path:
          return {
            description: t("llmGateway.header.description"),
            divider: true,
          };
        case ADMIN_ROUTES.AGENTS.path:
          return {
            description: tCustomize("agents.description"),
            divider: false,
            width: "lg",
            actions: [
              { label: tAgents("navigation.newAgent.label"), icon: SvgPlus },
            ],
          };
        case ADMIN_ROUTES.CONNECTORS.path:
          return { divider: false, width: "lg" };
        case ADMIN_ROUTES.INDEX_SETTINGS.path:
          return {
            description: t("indexSettings.header.description"),
            divider: false,
          };
        case ADMIN_ROUTES.INDEXING_STATUS.path:
          return {
            title: t("indexing.title"),
            divider: true,
            width: "xl",
            headerWidth: "sm",
          };
        case ADMIN_ROUTES.SKILLS.path:
          return {
            description: tCustomize("skills.description"),
            divider: false,
            width: "lg",
          };
        case ADMIN_ROUTES.INTEGRATIONS.path:
          return {
            description: tCustomize("integrations.description"),
            divider: false,
            width: "lg",
          };
        case ADMIN_ROUTES.PLUGINS.path:
          return {
            description: tCustomize("plugins.description"),
            divider: false,
            width: "lg",
          };
        case ADMIN_ROUTES.DISCORD_BOTS.path:
          return {
            description: t("discordBot.page.header.description", { appName }),
            divider: false,
          };
        case ADMIN_ROUTES.USERS.path:
          return {
            title: t("users.page.title"),
            divider: false,
            width: "lg",
            actions: [
              { label: t("users.page.inviteButton.label"), icon: SvgUserPlus },
            ],
          };
        case ADMIN_ROUTES.SCIM.path:
          return { description: t("scim.header.description"), divider: true };
        case ADMIN_ROUTES.API_KEYS.path:
          return {
            description: t("serviceAccounts.page.description", { appName }),
            divider: true,
          };
        case ADMIN_ROUTES.SECURITY_HARDENING.path:
          return { description: t("security.page.description"), divider: true };
        case ADMIN_ROUTES.SSO_PROVIDERS.path:
          return {
            description: t("ssoProviders.page.description"),
            divider: false,
            actions: [
              {
                label: t("ssoProviders.addProvider.button.label"),
                icon: SvgPlus,
              },
            ],
            searchItem: t("ssoProviders.search.item"),
          };
        case ADMIN_ROUTES.HOOKS.path:
          return {
            description: t("hooks.page.description", { appName }),
            divider: true,
          };
        case ADMIN_ROUTES.SPENDING_LIMITS.path:
          return {
            description: t("spendingLimits.page.description"),
            divider: true,
            width: "sm",
          };
        case ADMIN_ROUTES.USAGE.path:
          return {
            description: t("usage.page.description"),
            divider: false,
            dateRange: true,
            tabs: {
              value: parseUsageTab(tab),
              items: USAGE_TABS.map((value) => ({
                value,
                label: t(`usage.tabs.${value}.title`),
              })),
            },
          };
        case ADMIN_ROUTES.TRACING.path:
          return { description: t("tracing.page.description"), divider: true };
        case ADMIN_ROUTES.SERVICE_STATUS.path:
          return {
            description: t("serviceStatus.page.description"),
            divider: true,
            actions: [
              {
                label: t("serviceStatus.page.refresh"),
                icon: SvgRefreshCw,
                prominence: "secondary",
              },
            ],
          };
        default:
          return { divider: true };
      }
    },
    [t, tCustomize, appName, tab]
  );
}
