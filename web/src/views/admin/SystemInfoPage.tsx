"use client";

import { useTranslations } from "next-intl";
import { Text } from "@opal/components";
import { SvgBook } from "@opal/icons";
import { Section, SettingsLayouts } from "@opal/layouts";

interface SystemInfoPageProps {
  webVersion: string | null;
  backendVersion: string | null;
}

export default function SystemInfoPage({
  webVersion,
  backendVersion,
}: SystemInfoPageProps) {
  const t = useTranslations("admin.systemInfo");
  const rows = [
    { label: t("backendVersion.label"), value: backendVersion },
    { label: t("webVersion.label"), value: webVersion },
  ];
  return (
    <SettingsLayouts.Root>
      <SettingsLayouts.Header
        icon={SvgBook}
        title={t("version.title")}
        divider
      />
      <SettingsLayouts.Body gap={2}>
        {rows.map((row) => (
          <Section
            key={row.label}
            flexDirection="row"
            justifyContent="start"
            gap={0.25}
          >
            <Text color="text-05">{row.label}</Text>
            <Text color="text-03">{row.value ?? ""}</Text>
          </Section>
        ))}
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
