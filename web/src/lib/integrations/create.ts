"use client";

import { useTranslations } from "next-intl";
import { toast } from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
import { integrationHref, type PluginPagePath } from "@/lib/customize/paths";
import { connectWithOAuth } from "@/lib/integrations/connect";
import {
  useRefreshIntegrationLists,
  useSignInToOwnIntegration,
} from "@/lib/integrations/hooks";
import {
  createIntegration,
  startOrganizationOAuth,
} from "@/lib/integrations/svc";
import type { IntegrationCreate } from "@/lib/integrations/types";
import {
  integrationDetailHref,
  withConnectionTest,
} from "@/lib/integrations/utils";
import {
  oauthFailureMessage,
  opensOAuthInSystemBrowser,
} from "@/lib/oauth/launch";
import type { SignInDraft } from "@/sections/integrations/signIn";
import { availabilityAfterAdd } from "@/sections/integrations/IntegrationAccessFields";
import {
  accessChanges,
  type IntegrationAccessDraft,
} from "@/sections/integrations/IntegrationAccessSection";

interface FinishCreate {
  /** The user's own private integration, through the member routes. */
  own: boolean;
  /** The sign-in that the request saves. OAuth for the user's own account,
   * or for one organization account, goes on to the vendor's consent. */
  signIn: SignInDraft;
  /** The page that opened the add, which the add returns to with no
   * sign-in. */
  returnTo?: PluginPagePath;
  request: Omit<
    IntegrationCreate,
    "state" | "group_settings" | "added_user_ids"
  >;
  /** Who gets the integration, from the Access section of the add. */
  access: IntegrationAccessDraft;
}

/** Adds an integration and leaves the add page: the request, the list
 * refresh, the sign-in that the add starts, and the page that comes next.
 * Call it from the click, before any await, so the sign-in tab can open.
 * It throws the create error for the form to show. */
export function useFinishIntegrationCreate(): (
  create: FinishCreate
) => Promise<void> {
  const t = useTranslations("admin.integrations.add");
  const organizationCopy = useTranslations(
    "admin.integrations.detail.configuration.organization"
  );
  const navigation = useNavigation();
  const refreshIntegrationLists = useRefreshIntegrationLists();
  const signInToOwn = useSignInToOwnIntegration();

  return async function finishCreate({
    own,
    signIn,
    returnTo,
    request,
    access,
  }) {
    const consent =
      !returnTo &&
      signIn.authMethod === "oauth2" &&
      signIn.authMode === (own ? "individual" : "shared");
    // Popup blockers allow only a tab that opens in the click, before the
    // first await.
    const popup =
      consent && !opensOAuthInSystemBrowser()
        ? window.open("about:blank", "_blank")
        : null;
    const grants = accessChanges(
      { group_settings: [], user_grants: [] },
      access
    );
    const created = await createIntegration(
      {
        ...request,
        // Left out, the server gives its default: Available, or Off for a
        // scoped manager. Required waits until the setup is done.
        state: access.policy
          ? availabilityAfterAdd(access.policy, signIn)
          : undefined,
        group_settings: grants.group_settings.map((setting) => ({
          ...setting,
          state: setting.state && availabilityAfterAdd(setting.state, signIn),
        })),
        added_user_ids: grants.added_user_ids,
      },
      own
    ).catch((error: unknown) => {
      popup?.close();
      throw error;
    });
    toast.success(t("created", { name: created.name }));
    await refreshIntegrationLists();
    if (returnTo) {
      navigation.go(returnTo, { replace: true });
      return;
    }
    if (own) {
      const page = integrationHref(created.id);
      if (consent && (await signInToOwn(created, page, popup)) === "redirected")
        return;
      navigation.go(page, { replace: true });
      return;
    }
    const tab = created.setup_reason !== null ? "configuration" : "actions";
    // The admin's own account of a sign-in for each user is not connected
    // yet, so a test would only ask to connect it.
    const detail =
      signIn.authMode === "individual"
        ? integrationDetailHref(created.id, tab)
        : withConnectionTest(integrationDetailHref(created.id, tab));
    if (consent) {
      const signedIn = await connectWithOAuth(
        (path) => startOrganizationOAuth(created.id, path),
        detail,
        undefined,
        popup
      ).catch((error: unknown) => {
        const message = oauthFailureMessage(error, organizationCopy("failed"));
        if (message) toast.error(message);
        return null;
      });
      if (signedIn === "redirected") return;
    }
    // Replace the add page, so Back does not open it again.
    navigation.go(detail, { replace: true });
  };
}

/** Scrolls to the first error message in a create form and focuses its
 * field. Call it after the errors render, such as in `flushSync`. */
export function revealFirstError(form: HTMLElement | null) {
  const message = form?.querySelector('[data-content-color="error"]');
  if (!message) return;
  const field = message.closest(".opal-input-layout");
  (field ?? message).scrollIntoView?.({ block: "center", behavior: "smooth" });
  field
    ?.querySelector<HTMLElement>("input, textarea, button")
    ?.focus({ preventScroll: true });
}
