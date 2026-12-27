"use client";

import { useTranslations } from "next-intl";
import { usePathname } from "@opal/navigation";
import { SettingsLayouts } from "@opal/layouts";
import { SvgSliders } from "@opal/icons";

interface LayoutProps {
  children: React.ReactNode;
}

export default function Layout({ children }: LayoutProps) {
  const t = useTranslations("settings.layout");
  const pathname = usePathname();
  return (
    <SettingsLayouts.Root>
      <SettingsLayouts.Header
        icon={SvgSliders}
        title={t("header.title")}
        divider
      />
      {/* The layout stays mounted from one page to the next, so the body
          would animate in only one time. A key per page plays it again. */}
      <SettingsLayouts.Body key={pathname}>{children}</SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
