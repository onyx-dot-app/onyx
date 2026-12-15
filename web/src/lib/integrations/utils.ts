import { ADMIN_ROUTES } from "@/lib/admin-routes";
import type { CustomizePanel } from "@/lib/customize/paths";
import type {
  AdminIntegration,
  CatalogIntegrationView,
  EffectivePolicy,
  PolicyValue,
} from "@/lib/integrations/types";

/** Whether the user can set up the catalog entry from a panel: in Customize
 * as their own private integration, in Admin for the organization. */
export function canSetUpCatalogEntry(
  entry: Pick<CatalogIntegrationView, "can_set_up" | "can_set_up_personally">,
  panel: CustomizePanel
): boolean {
  return panel === "customize" ? entry.can_set_up_personally : entry.can_set_up;
}

export type IntegrationDetailTab = "overview" | "configuration" | "actions";

export function parseIntegrationTab(
  value: string | null
): IntegrationDetailTab {
  return value === "configuration" || value === "actions" ? value : "overview";
}

/** The URL param that runs a connection test when the detail page opens,
 * as it does right after Add. */
export const CONNECTION_TEST_PARAM = "test";

export function withConnectionTest(
  href: ReturnType<typeof integrationDetailHref>
): `/admin/integrations/${string}` {
  return `${href}${href.includes("?") ? "&" : "?"}${CONNECTION_TEST_PARAM}=1`;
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

/** A policy from the API as a value that a person saves. The API never
 *  sends a saved Auto (it is a chat's approval mode); Auto reads as Ask, as
 *  the migration that removed it does. */
export function savedPolicy(value: EffectivePolicy): PolicyValue {
  return value === "auto" ? "ask" : value;
}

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
