import { ADMIN_ROUTES } from "@/lib/admin-routes";
import type {
  AdminIntegration,
  EffectivePolicy,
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

const POLICY_ORDER: readonly EffectivePolicy[] = [
  "allow",
  "auto",
  "ask",
  "blocked",
];

/** The stricter of two policy values, in the backend order. */
export function stricterPolicy(
  a: EffectivePolicy,
  b: EffectivePolicy
): EffectivePolicy {
  return POLICY_ORDER.indexOf(a) >= POLICY_ORDER.indexOf(b) ? a : b;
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
      Number(b.setup_reason !== null) - Number(a.setup_reason !== null) ||
      a.name.localeCompare(b.name, locale)
  );
}
