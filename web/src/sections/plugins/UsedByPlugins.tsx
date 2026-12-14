"use client";

import { useTranslations } from "next-intl";
import { Card, LineItemButton } from "@opal/components";
import { Section } from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
import { pluginHref, type CustomizePanel } from "@/lib/customize/paths";
import useUserSkills from "@/hooks/useUserSkills";
import { PanelSection } from "@/sections/customize/CustomizePanel";
import PagedList from "@/sections/customize/PagedList";
import { skillIcon } from "@/sections/customize/skillIcon";

interface UsedByPluginsProps {
  integrationId: number;
  panel: CustomizePanel;
}

export default function UsedByPlugins({
  integrationId,
  panel,
}: UsedByPluginsProps) {
  const t = useTranslations("customize.integrationPage.usedBy");
  const navigation = useNavigation();
  const { data } = useUserSkills();
  const plugins = (data?.customs ?? []).filter((skill) =>
    skill.integration_ids.includes(integrationId)
  );
  if (plugins.length === 0) return null;
  return (
    <PanelSection title={t("title", { count: plugins.length })}>
      <Card padding={1} rounding={4} border="solid" color="background-tint-01">
        <Section gap={1} alignItems="stretch" height="auto">
          <PagedList items={plugins}>
            {(shown) => (
              <Section gap={0} alignItems="stretch" height="auto">
                {shown.map((plugin) => (
                  <LineItemButton
                    key={plugin.id}
                    icon={skillIcon(plugin)}
                    title={plugin.name}
                    titleMaxLines={1}
                    aria-label={t("open", { name: plugin.name })}
                    onClick={() =>
                      navigation.go(pluginHref(plugin.id, undefined, panel))
                    }
                  />
                ))}
              </Section>
            )}
          </PagedList>
        </Section>
      </Card>
    </PanelSection>
  );
}
