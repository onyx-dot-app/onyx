import type {
  CatalogIntegrationView,
  MemberIntegration,
} from "@/lib/integrations/types";
import { canSetUpCatalogEntry } from "@/lib/integrations/utils";

/** What a search of the Integrations tab matches: the card's title and
 * description. */
export function integrationSearchText(
  integration: MemberIntegration,
  description: string | undefined
): string {
  return [integration.name, description ?? ""].join("\n");
}

/** The catalog entries of From Onyx: each one that the user can connect as
 * their own. An entry that the user could only request is left out, and so
 * is one whose app an integration already lets the user sign in to as
 * themself. An organization account or an unfinished setup of the app keeps
 * the entry. */
export function fromOnyxEntries(
  entries: readonly CatalogIntegrationView[],
  integrations: readonly MemberIntegration[]
): CatalogIntegrationView[] {
  // An integration lets the user sign in to its app as themself: the
  // user's own private one, or one with a sign-in for each user that the
  // organization has set up for them.
  const covered = new Set(
    integrations
      .filter(
        (integration) =>
          integration.private_to_you ||
          (integration.auth_mode === "individual" &&
            integration.access.state !== "not_available")
      )
      .map((integration) => integration.catalog_key)
  );
  return entries.filter(
    (entry) =>
      canSetUpCatalogEntry(entry, "customize") && !covered.has(entry.key)
  );
}
