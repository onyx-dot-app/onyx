"use client";

import { useTranslations } from "next-intl";
import { SettingsLayouts } from "@opal/layouts";
import { SvgOnyxOctagon } from "@opal/icons";
import { useUrlPathname } from "@opal/navigation";

/** The agent editor while it loads, titled for a new agent or an edit. */
export default function AgentEditorLoading() {
  const t = useTranslations("agents");
  // The URL of the click, which chose this loader.
  const pathname = useUrlPathname();
  return (
    <SettingsLayouts.Loading
      icon={SvgOnyxOctagon}
      title={
        pathname === "/app/agents/create"
          ? t("editor.header.createTitle")
          : t("editor.header.editTitle")
      }
    />
  );
}
