import { ADMIN_ROUTES } from "@/lib/admin-routes";
import type { CustomizePanel } from "@/lib/customize/paths";
import type {
  AdminIntegration,
  CatalogEntryProduct,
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

type CatalogClientFacts = Pick<
  CatalogIntegrationView,
  "needs_oauth_client" | "onyx_client_available"
>;

/** Without Onyx's own client, a catalog entry that needs a client asks for
 * the organization's own. */
export function ownClientRequired(entry: CatalogClientFacts): boolean {
  return entry.needs_oauth_client && !entry.onyx_client_available;
}

/** Whether a product of the catalog entry can be on. The organization's
 * own client serves each product; the default client serves the products
 * that the catalog allows. */
export function productAllowed(
  product: Pick<CatalogEntryProduct, "allowed">,
  ownClient: boolean
): boolean {
  return ownClient || product.allowed;
}

export type IntegrationDetailTab = "overview" | "configuration" | "actions";

/** The sections of the Configuration tab, in their order on the tab. */
export type IntegrationConfigurationSection =
  | "apps"
  | "signIn"
  | "access"
  | "advanced";

/** The element of each Configuration section that takes focus when a page
 * opens the section. */
export type ConfigurationTargets = Partial<
  Record<IntegrationConfigurationSection, HTMLElement | null>
>;

export function parseIntegrationTab(
  value: string | null
): IntegrationDetailTab {
  return value === "configuration" || value === "actions" ? value : "overview";
}

/** The URL param of the Configuration section that the detail page opens
 * and focuses, such as the Access section that Move to organization
 * opens. */
export const CONFIGURATION_SECTION_PARAM = "section";

/** The admin page of an integration, opened at one Configuration section. */
export function integrationSectionHref(
  id: number,
  section: IntegrationConfigurationSection
): `/admin/integrations/${number}?${string}` {
  return `${integrationDetailHref(id)}?${new URLSearchParams([
    ["tab", "configuration"],
    [CONFIGURATION_SECTION_PARAM, section],
  ])}`;
}

/** A Configuration section from the URL; null for anything else. */
export function parseConfigurationSection(
  value: string | null
): IntegrationConfigurationSection | null {
  return value === "apps" ||
    value === "signIn" ||
    value === "access" ||
    value === "advanced"
    ? value
    : null;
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
