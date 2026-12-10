import { loadPage } from "@opal/navigation";
import { launchOAuth, OAuthLaunchError } from "@/lib/oauth/launch";
import type { MemberIntegration } from "@/lib/integrations/types";

/** What a member does to fix the connection, or null when there is nothing to do. */
export type ConnectAction = "connect" | "reconnect" | null;

export function connectAction(integration: MemberIntegration): ConnectAction {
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

/** The connection does not work and only an admin can fix it. */
export function needsAdmin(integration: MemberIntegration): boolean {
  return (
    connectAction(integration) === null &&
    integration.status.state !== "connected" &&
    integration.auth_method !== "onyx_login"
  );
}

/** The page could not keep its state, so the sign-in did not leave it. */
export class RedirectRefusedError extends Error {
  constructor() {
    super("redirect_refused");
    this.name = "RedirectRefusedError";
  }
}

/**
 * Runs an OAuth sign-in in a new tab and resolves when the callback page
 * reports. `start` returns the authorization URL for a return path. When the
 * browser blocks the tab, the sign-in continues in this tab and the callback
 * returns to `returnPath`; the result is then "redirected".
 */
export async function connectWithOAuth(
  start: (returnPath: string) => Promise<string>,
  returnPath: string,
  /** Called after the sign-in started, just before the page leaves.
   * Returns false to stay on the page, for example when it could not keep
   * its state for the return. */
  beforeRedirect?: () => boolean | void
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
    if (beforeRedirect?.() === false) throw new RedirectRefusedError();
    loadPage(url);
    return "redirected";
  }
}
