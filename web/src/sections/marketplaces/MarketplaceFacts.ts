"use client";

import { useTranslations } from "next-intl";
import type { MarketplaceDetail } from "@/lib/marketplaces/types";
import { useInstallationPolicyCopy } from "@/lib/skills/hooks";
import type { DetailFact } from "@/sections/customize/CustomizeDetailLayout";
import { useLastSyncCopy } from "@/sections/marketplaces/MarketplaceSyncStatus";

/** The source, scope, login and sync of a marketplace, as label and value. */
export function useMarketplaceFacts(): (
  marketplace: MarketplaceDetail
) => DetailFact[] {
  const t = useTranslations("plugins.marketplaces");
  const lastSync = useLastSyncCopy(false);
  const policyCopy = useInstallationPolicyCopy();
  return (marketplace) => [
    {
      label: t("source.repository"),
      value: marketplace.repository,
      copy: {
        text: `https://github.com/${marketplace.repository}`,
        label: t("copyLink"),
      },
      mono: true,
    },
    {
      label: t("source.folder"),
      value: marketplace.folder ?? t("source.root"),
      mono: marketplace.folder !== null,
    },
    {
      label: t("source.ref"),
      value: marketplace.ref ?? t("source.defaultBranch"),
      mono: marketplace.ref !== null,
    },
    ...(marketplace.last_synced_revision
      ? [
          {
            label: t("source.commit"),
            value: marketplace.last_synced_revision.slice(0, 12),
            mono: true,
          },
        ]
      : []),
    { label: t("detail.scope"), value: t(`scope.${marketplace.scope}`) },
    ...(marketplace.default_installation_policy
      ? [
          {
            label: t("defaultAccess.title"),
            value: policyCopy.label(marketplace.default_installation_policy),
          },
        ]
      : []),
    {
      label: t("detail.login"),
      value: marketplace.login_user?.email ?? t("detail.noLogin"),
    },
    { label: t("detail.lastSync"), value: lastSync(marketplace) },
  ];
}
