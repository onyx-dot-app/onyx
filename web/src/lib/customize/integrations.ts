import { sortByName } from "@/lib/customize/catalog";
import type { MemberIntegration } from "@/lib/integrations/types";

/** What a search of the Integrations tab matches: the card's title and
 * description, and the owner's email. */
export function integrationSearchText(
  integration: MemberIntegration,
  description: string | undefined
): string {
  return [
    integration.name,
    description ?? "",
    integration.access.owner_email ?? "",
  ].join("\n");
}

/** The integrations that the user connected, by name. */
export function connectedIntegrations(
  integrations: readonly MemberIntegration[],
  locale: string
): MemberIntegration[] {
  return sortByName(
    integrations.filter(
      (integration) => integration.access.state === "connected"
    ),
    (integration) => integration.name,
    locale
  );
}
