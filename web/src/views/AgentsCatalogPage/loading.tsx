"use client";

import { useTranslations } from "next-intl";
import { SettingsLayouts } from "@opal/layouts";

/** The agents catalog while it loads. */
export default function AgentsCatalogLoading() {
  const t = useTranslations("agents");
  return (
    <SettingsLayouts.Loading width="lg" title={t("navigation.header.title")} />
  );
}
