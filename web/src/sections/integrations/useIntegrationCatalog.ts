import { useLocale } from "next-intl";
import type { IconFunctionComponent } from "@opal/types";
import { appType, getAppTypeLogo } from "@/lib/integrations/registry";
import {
  useAdminIntegrations,
  useIntegrationPresets,
} from "@/lib/integrations/hooks";
import type { IntegrationPreset } from "@/lib/integrations/types";

export interface CatalogItem {
  id: string;
  name: string;
  icon: IconFunctionComponent;
  preset: IntegrationPreset;
}

export function useIntegrationCatalog(enabled: boolean): CatalogItem[] {
  const locale = useLocale();
  const presets = useIntegrationPresets(enabled);
  const integrations = useAdminIntegrations(enabled);
  const failed = Boolean(presets.error || integrations.error);
  const added = new Set(
    (integrations.data ?? []).map((integration) => integration.preset_id)
  );
  return (failed ? [] : (presets.data ?? []))
    .filter((preset) => !added.has(preset.id))
    .map((preset) => ({
      id: preset.id,
      name: preset.name,
      icon: getAppTypeLogo(appType(preset.id)),
      preset,
    }))
    .sort((a, b) =>
      a.name.localeCompare(b.name, locale, { sensitivity: "base" })
    );
}
