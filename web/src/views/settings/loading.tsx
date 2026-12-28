"use client";

import { useTranslations } from "next-intl";
import { SettingsLayouts } from "@opal/layouts";
import { SvgSliders } from "@opal/icons";

/**
 * A personal settings page while its route loads: the header that
 * `/app/settings`'s layout gives every one of them, over the page loader.
 */
export default function SettingsPagesLoading() {
  const t = useTranslations("settings.layout");
  return (
    <SettingsLayouts.Loading
      icon={SvgSliders}
      title={t("header.title")}
      divider
    />
  );
}
