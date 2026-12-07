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

export function groupIntegrations(
  integrations: readonly MemberIntegration[],
  locale: string
): Record<IntegrationGroup, MemberIntegration[]> {
  const groups: Record<IntegrationGroup, MemberIntegration[]> = {
    on: [],
    available: [],
    unavailable: [],
  };
  const required = (integration: MemberIntegration) =>
    Number(integration.access.installation_policy === "REQUIRED");
  const sorted = [...integrations].sort(
    (a, b) =>
      required(b) - required(a) ||
      a.name.localeCompare(b.name, locale, { sensitivity: "base" })
  );
  for (const integration of sorted)
    groups[integrationGroup(integration)].push(integration);
  return groups;
}
