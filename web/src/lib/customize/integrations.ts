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
    // The server keeps it on while the sign-in is missing or expired, so
    // chat still offers it.
    case "sign_in":
    case "on":
      return "on";
  }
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
  const required = (integration: MemberIntegration) =>
    Number(integration.access.installation_policy === "REQUIRED");
  const sorted = [...integrations].sort(
    (a, b) =>
      required(b) - required(a) ||
      a.name.localeCompare(b.name, locale, { sensitivity: "base" })
  );
  for (const integration of sorted) {
    const text = `${integration.name} ${integration.description ?? ""}`;
    if (search && !text.toLocaleLowerCase(locale).includes(search)) continue;
    groups[integrationGroup(integration)].push(integration);
  }
  return groups;
}
