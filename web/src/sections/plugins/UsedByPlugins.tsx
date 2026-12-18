"use client";

import { useTranslations } from "next-intl";
import { LineItemButton } from "@opal/components";
import { Section } from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
import { pluginHref, type CustomizePanel } from "@/lib/customize/paths";
import useUserSkills from "@/hooks/useUserSkills";
import DetailSection, {
  DetailSectionRow,
} from "@/sections/customize/DetailSection";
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
  const title = t("title", { count: plugins.length });
  // A card of the Overview, as the plugin Overview's Skills and
  // Integrations are.
  return (
    <DetailSection title={title}>
      <DetailSectionRow label={title}>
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
      </DetailSectionRow>
    </DetailSection>
  );
}
