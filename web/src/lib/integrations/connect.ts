import { loadPage } from "@opal/navigation";
import { launchOAuth, OAuthLaunchError } from "@/lib/oauth/launch";
import type {
  IntegrationAccess,
  IntegrationStateReason,
  MemberIntegration,
} from "@/lib/integrations/types";

/** What Connect does for an integration that is not connected.
 * "sign_in": the user's own sign-in, OAuth or the API key form, which also
 * turns the integration on for the user.
 * "turn_on": the user's choice only, because the connection works without a
 * new sign-in.
 * null: Connect cannot fix the connection. An Onyx login works again only
 * after the user signs in to Onyx again with single sign-on. */
export function connectStep(
  integration: Pick<MemberIntegration, "auth_method" | "auth_mode" | "status">
): "sign_in" | "turn_on" | null {
  if (integration.status.state === "connected") return "turn_on";
  if (integration.auth_method === "onyx_login") return null;
  return (integration.auth_method === "oauth2" ||
    integration.auth_method === "api_key") &&
    integration.auth_mode === "individual"
    ? "sign_in"
    : "turn_on";
}

/** Whether Connect can fix an integration that is not connected. Else the
 * member sees only the server's reason. */
export function canConnect(
  integration: Pick<
    MemberIntegration,
    "access" | "auth_method" | "auth_mode" | "status"
  >
): boolean {
  const { state } = integration.access;
  return !(
    state === "not_available" ||
    (state === "not_connected" && connectStep(integration) === null)
  );
}

/** Whether Connect signs in again to a connection that the user had: the
 * sign-in expired, was revoked, changed settings, or needs more access. */
export function signsInAgain(
  access: Pick<IntegrationAccess, "reason">
): boolean {
  return (
    access.reason === "sign_in_expired" ||
    access.reason === "sign_in_revoked" ||
    access.reason === "sign_in_settings_changed" ||
    access.reason === "needs_more_access"
  );
}

/** Whether only someone who sets the integration up can fix it: the
 * organization's setup is missing or unfinished. */
export function waitsForSetup(access: {
  reason?: IntegrationStateReason | null;
}): boolean {
  return (
    access.reason === "not_set_up" ||
    access.reason === "missing_client" ||
    access.reason === "missing_header_template" ||
    access.reason === "organization_not_connected"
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
  beforeRedirect?: () => boolean | void,
  /** A blank tab that the click opened before an await. */
  popup?: Window | null
): Promise<"connected" | "redirected"> {
  try {
    await launchOAuth(() => start(returnPath), { popup });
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
