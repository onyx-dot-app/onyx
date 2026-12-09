import {
  isInstalled,
  sortByName,
  type InstallState,
} from "@/lib/customize/catalog";
import { connectAction } from "@/lib/integrations/connect";
import type { MemberIntegration } from "@/lib/integrations/types";

/** What an integration's card shows under its title: why it waits for
 * setup, else its description (`useIntegrationDescription`). */
export function integrationCardDescription(
  { integration, state }: IntegrationRow,
  describe: (integration: MemberIntegration) => string | undefined
): string | undefined {
  return state === "needsSetup"
    ? (integration.status.reason ?? describe(integration))
    : describe(integration);
}

/** What a search of the Integrations tab matches: the card's title and
 * description, and the owner's email. */
export function integrationSearchText(
  row: IntegrationRow,
  describe: (integration: MemberIntegration) => string | undefined
): string {
  return [
    row.integration.name,
    integrationCardDescription(row, describe) ?? "",
    row.integration.access.owner_email ?? "",
  ].join("\n");
}

/** A member has an integration when it is on, Required when the install
 * setting requires it. One that is on but needs a fix the member cannot
 * make, such as an expired organization sign-in, is still on; its page
 * says what is wrong. Anything else the member can fix is Install, which
 * turns it on and signs in, or, for a Required one, Sign in. One that waits
 * for setup needs a user who can set it up. */
export function integrationInstallState(
  integration: MemberIntegration
): InstallState {
  const { access } = integration;
  if (integration.status.state === "not_set_up")
    return access.can_manage ? "needsSetup" : "unavailable";
  const required = access.installation_policy === "REQUIRED";
  switch (access.state) {
    case "on":
      return required ? "required" : "installed";
    case "turn_on":
      return "install";
    case "sign_in":
      if (connectAction(integration) === null)
        return required ? "required" : "installed";
      return required ? "requiredSignIn" : "install";
    case "no_access":
    case "turned_off":
      return "unavailable";
  }
}

/** Why the connection does not work for the user: the sign-in expired, or
 * the integration is on and nobody signed in. Null when it works, or when it
 * is off and nobody signed in yet. An expired sign-in counts whether or not
 * the user turned it on, because turning it on does not fix it. */
export function integrationSignInProblem(
  integration: MemberIntegration
): "expired" | "missing" | null {
  const { state } = integration.status;
  if (state === "needs_reconnect") return "expired";
  if (state === "not_connected" && integration.access.state === "sign_in")
    return "missing";
  return null;
}

export interface IntegrationRow {
  integration: MemberIntegration;
  state: InstallState;
}

/** The integrations a member sees, with their states: the ones the member
 * can act on, the member's own, and the ones the member turned on, whose
 * pages say what changed. */
export function listIntegrations(
  integrations: readonly MemberIntegration[]
): IntegrationRow[] {
  return integrations.flatMap((integration) => {
    const state = integrationInstallState(integration);
    const { access } = integration;
    return state !== "unavailable" ||
      access.is_owner ||
      access.user_choice === true
      ? [{ integration, state }]
      : [];
  });
}

/** The integrations that the user has, by name. */
export function installedIntegrations(
  integrations: readonly MemberIntegration[],
  locale: string
): IntegrationRow[] {
  return sortByName(
    listIntegrations(integrations).filter((row) => isInstalled(row.state)),
    (row) => row.integration.name,
    locale
  );
}
