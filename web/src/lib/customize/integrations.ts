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

function required(integration: MemberIntegration): boolean {
  return integration.access.installation_policy === "REQUIRED";
}

export function groupIntegrations(
  integrations: readonly MemberIntegration[],
  query: string,
  locale: string
): Record<IntegrationGroup, MemberIntegration[]> {
  const search = query.trim().toLocaleLowerCase(locale);
  const groups: Record<IntegrationGroup, MemberIntegration[]> = {
    on: [],
    available: [],
    unavailable: [],
  };
  const sorted = [...integrations].sort(
    (a, b) =>
      Number(required(b)) - Number(required(a)) ||
      a.name.localeCompare(b.name, locale, { sensitivity: "base" })
  );
  for (const integration of sorted) {
    const text = `${integration.name} ${integration.description ?? ""}`;
    if (search && !text.toLocaleLowerCase(locale).includes(search)) continue;
    groups[integrationGroup(integration)].push(integration);
  }
  return groups;
}
