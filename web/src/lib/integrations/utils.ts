import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { INSTALLATION_POLICIES } from "@/lib/skills/installationPolicy";
import type {
  AdminIntegration,
  IntegrationAvailability,
} from "@/lib/integrations/types";

export type IntegrationDetailTab = "overview" | "configuration" | "actions";

export function parseIntegrationTab(
  value: string | null
): IntegrationDetailTab {
  return value === "configuration" || value === "actions" ? value : "overview";
}

export function integrationDetailHref(
  id: number,
  tab?: IntegrationDetailTab
): `/admin/integrations/${number}` | `/admin/integrations/${number}?${string}` {
  const path: `/admin/integrations/${number}` = `${ADMIN_ROUTES.INTEGRATIONS.path}/${id}`;
  return tab && tab !== "overview" ? `${path}?tab=${tab}` : path;
}

export function integrationAvailability(
  integration: Pick<AdminIntegration, "enabled" | "installation_policy">
): IntegrationAvailability {
  return integration.enabled ? integration.installation_policy : "OFF";
}

const AVAILABILITIES: readonly IntegrationAvailability[] = [
  "OFF",
  ...INSTALLATION_POLICIES,
];

export function isIntegrationAvailability(
  value: string
): value is IntegrationAvailability {
  return AVAILABILITIES.some((availability) => availability === value);
}

export function parsePositiveId(value: string | undefined): number | null {
  if (!value || !/^\d+$/.test(value)) return null;
  const id = Number(value);
  return Number.isSafeInteger(id) && id > 0 ? id : null;
}

export function sortIntegrations(
  integrations: AdminIntegration[],
  locale: string
): AdminIntegration[] {
  return [...integrations].sort(
    (a, b) =>
      Number(b.needs_setup) - Number(a.needs_setup) ||
      a.name.localeCompare(b.name, locale)
  );
}
