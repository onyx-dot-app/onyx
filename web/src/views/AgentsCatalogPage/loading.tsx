"use client";

import { SvgOnyxOctagon } from "@opal/icons";
import { useTranslations } from "next-intl";
import { SettingsLayouts } from "@opal/layouts";

/** The agents catalog while it loads. */
export default function AgentsCatalogLoading() {
  const t = useTranslations("agents");
  return (
    <SettingsLayouts.Loading
      icon={SvgOnyxOctagon}
      width="lg"
      title={t("navigation.header.title")}
    />
  );
}
