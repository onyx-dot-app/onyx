"use client";

import { useCallback, useMemo } from "react";
import { useTranslations } from "next-intl";
import type { AdminRouteEntry } from "@/lib/admin-routes";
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
      languageModels: t("adminNav.items.languageModels.label"),
      webSearch: t("adminNav.items.webSearch.label"),
      imageGeneration: t("adminNav.items.imageGeneration.label"),
      voice: t("adminNav.items.voice.label"),
      decisionModels: t("adminNav.items.decisionModels.label"),
      codeInterpreter: t("adminNav.items.codeInterpreter.label"),
      chatPreferences: t("adminNav.items.chatPreferences.label"),
      llmGateway: t("adminNav.items.llmGateway.label"),
      craftAccess: t("adminNav.items.craftAccess.label"),
      craftApps: t("adminNav.items.craftApps.label"),
      skills: t("adminNav.items.skills.label"),
      craftPreferences: t("adminNav.items.craftPreferences.label"),
      customAnalytics: t("adminNav.items.customAnalytics.label"),
      agents: t("adminNav.items.agents.label"),
      integrations: t("adminNav.items.integrations.label"),
      plugins: t("adminNav.items.plugins.label"),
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
      analytics: t("adminNav.items.analytics.label"),
      queryHistory: t("adminNav.items.queryHistory.label"),
      tracing: t("adminNav.items.tracing.label"),
      exportLogs: t("adminNav.items.exportLogs.label"),
      serviceStatus: t("adminNav.items.serviceStatus.label"),
      sandboxStatus: t("adminNav.items.sandboxStatus.label"),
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
