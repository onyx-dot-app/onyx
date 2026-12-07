import { connectAction } from "@/lib/integrations/connect";
import type { MemberIntegration } from "@/lib/integrations/types";

type IntegrationGroup = "on" | "available" | "unavailable";

export function integrationGroup(
  integration: MemberIntegration
): IntegrationGroup {
  if (integration.status.state === "not_set_up") return "unavailable";
  switch (integration.access.state) {
    case "no_access":
    case "turned_off":
      return "unavailable";
    case "turn_on":
      return "available";
    case "sign_in":
      return connectAction(integration) === null ? "on" : "available";
    case "on":
      return "on";
  }
}

/** What a search of the Integrations tab matches. */
export function integrationSearchText(integration: MemberIntegration): string {
  return `${integration.name} ${integration.description ?? ""}`;
}

type IntegrationSource = "organization" | "shared" | "mine";

/** The catalog source of an integration. As in Skills and Plugins, the
 * user's own integration is "mine" even when it is shared with everyone. */
function integrationSource(integration: MemberIntegration): IntegrationSource {
  const { shared_with_everyone, is_owner } = integration.access;
  if (is_owner) return "mine";
  return shared_with_everyone ? "organization" : "shared";
}

interface GroupedIntegrations {
  /** What the user installed. */
  on: MemberIntegration[];
  /** What the user can install, by catalog source. */
  available: Record<IntegrationSource, MemberIntegration[]>;
}

/** The integrations of the Integrations tab, Required first, then by name.
 * One the user cannot use is left out. */
export function groupIntegrations(
  integrations: readonly MemberIntegration[],
  locale: string
): GroupedIntegrations {
  const groups: GroupedIntegrations = {
    on: [],
    available: { organization: [], shared: [], mine: [] },
  };
  const required = (integration: MemberIntegration) =>
    Number(integration.access.installation_policy === "REQUIRED");
  const sorted = [...integrations].sort(
    (a, b) =>
      required(b) - required(a) ||
      a.name.localeCompare(b.name, locale, { sensitivity: "base" })
  );
  for (const integration of sorted) {
    const group = integrationGroup(integration);
    if (group === "on") groups.on.push(integration);
    else if (group === "available")
      groups.available[integrationSource(integration)].push(integration);
  }
  return groups;
}
