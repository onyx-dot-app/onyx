import { useMemo } from "react";
import { useLocale } from "next-intl";
import type { IconFunctionComponent } from "@opal/types";
import { appType, getAppTypeLogo } from "@/lib/integrations/registry";
import {
  useAdminIntegrations,
  useIntegrationPresets,
} from "@/lib/integrations/hooks";
import type { IntegrationPreset } from "@/lib/integrations/types";

/** An app of the catalog that Onyx provides. */
export interface IntegrationCatalogApp {
  id: string;
  name: string;
  icon: IconFunctionComponent;
  preset: IntegrationPreset;
}

/** The catalog apps that are not added yet, by name. */
export function useIntegrationCatalog(enabled: boolean) {
  const locale = useLocale();
  const presets = useIntegrationPresets(enabled);
  const integrations = useAdminIntegrations(enabled);
  const failed = Boolean(presets.error || integrations.error);
  const items = useMemo((): IntegrationCatalogApp[] => {
    if (failed) return [];
    const added = new Set(
      (integrations.data ?? []).map((integration) => integration.preset_id)
    );
    return (presets.data ?? [])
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
  }, [failed, integrations.data, presets.data, locale]);
  return {
    items,
    loading: presets.isLoading || integrations.isLoading,
    failed,
  };
}
