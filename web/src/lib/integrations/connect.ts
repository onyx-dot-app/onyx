import { loadPage } from "@opal/navigation";
import { launchOAuth, OAuthLaunchError } from "@/lib/oauth/launch";
import type { MemberIntegration } from "@/lib/integrations/types";

/** What a member does to fix the connection, or null when there is nothing to do. */
export type ConnectAction = "connect" | "reconnect" | null;

export function connectAction(integration: MemberIntegration): ConnectAction {
  // An admin turned it off, so a sign-in gives nothing.
  if (integration.access.state === "turned_off") return null;
  if (
    integration.auth_method !== "oauth2" &&
    integration.auth_method !== "api_key"
  )
    return null;
  // Only an admin connects the organization account.
  if (integration.auth_mode === "shared") return null;
  if (integration.status.state === "not_connected") return "connect";
  if (integration.status.state === "needs_reconnect") return "reconnect";
  return null;
}

export function requiredSignIns(
  integrations: readonly MemberIntegration[]
): MemberIntegration[] {
  return integrations.filter(
    (integration) =>
      integration.access.installation_policy === "REQUIRED" &&
      integration.access.state === "sign_in" &&
      connectAction(integration) !== null
  );
}

/** The connection does not work and only an admin can fix it. */
export function needsAdmin(integration: MemberIntegration): boolean {
  return (
    connectAction(integration) === null &&
    integration.access.state !== "turned_off" &&
    integration.status.state !== "connected" &&
    integration.auth_method !== "onyx_login"
  );
}

/**
 * Runs an OAuth sign-in in a new tab and resolves when the callback page
 * reports. `start` returns the authorization URL for a return path. When the
 * browser blocks the tab, the sign-in continues in this tab and the callback
 * returns to `returnPath`; the result is then "redirected".
 */
export async function connectWithOAuth(
  start: (returnPath: string) => Promise<string>,
  returnPath: string
): Promise<"connected" | "redirected"> {
  try {
    await launchOAuth(() => start(returnPath));
    return "connected";
  } catch (error) {
    if (
      !(error instanceof OAuthLaunchError) ||
      error.reason !== "popup_blocked"
    )
      throw error;
    const url = await start(returnPath);
    loadPage(url);
    return "redirected";
  }
}
