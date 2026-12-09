"use client";

import { useRef, useState } from "react";
import { useTranslations } from "next-intl";
import InstallToggleButton from "@/sections/customize/InstallToggleButton";
import { useSWRConfig } from "swr";
import { IconTooltip, Text, type DropdownMenuItem } from "@opal/components";
import { Section, toast } from "@opal/layouts";
import { richNodes } from "@opal/utils";
import { SvgOrganization, SvgShare, SvgUnplug } from "@opal/icons";
import MoreMenu from "@/sections/customize/MoreMenu";
import { InstallControl } from "@/sections/customize/CustomizeList";
import { isInstalled, type InstallState } from "@/lib/customize/catalog";
import {
  integrationInstallState,
  integrationSignInProblem,
} from "@/lib/customize/integrations";
import { integrationHref } from "@/lib/customize/paths";
import { connectAction } from "@/lib/integrations/connect";
import {
  deleteUserConnection,
  setIntegrationEnabled,
  setIntegrationInstallationPolicy,
} from "@/lib/integrations/svc";
import type { AuthMode, MemberIntegration } from "@/lib/integrations/types";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import { Permission } from "@/lib/types";
import GenericConfirmModal from "@/sections/modals/GenericConfirmModal";
import { useIntegrationConnect } from "@/sections/plugins/IntegrationConnectButton";
import ShareIntegrationModal from "@/sections/plugins/ShareIntegrationModal";

/** Why the user cannot use an integration, or null when the user can. */
export function useIntegrationStateReason() {
  const t = useTranslations("integrations.memberState");
  return (integration: Pick<MemberIntegration, "access">): string | null => {
    const { state, owner_email } = integration.access;
    if (state === "turned_off") return t("turned_off.reason");
    if (state !== "no_access") return null;
    return owner_email
      ? t("no_access.reasonOwner", { owner: owner_email })
      : t("no_access.reason");
  };
}

/** The account the user's calls use. A migrated custom app in individual
 * mode can call with the organization account. */
function accessMode(
  integration: Pick<MemberIntegration, "auth_mode" | "status">
): AuthMode {
  return integration.auth_mode === "individual" &&
    integration.status.uses_organization_connection
    ? "shared"
    : integration.auth_mode;
}

function hasOwnConnection(integration: MemberIntegration): boolean {
  const { state } = integration.status;
  return (
    accessMode(integration) === "individual" &&
    (state === "connected" || state === "needs_reconnect")
  );
}

/** Turns the integration off and deletes the user's own connection. */
export async function uninstallIntegration(
  integration: MemberIntegration
): Promise<void> {
  await setIntegrationEnabled(integration.id, false);
  if (hasOwnConnection(integration)) await deleteUserConnection(integration.id);
}

export function useIntegrationChange() {
  const t = useTranslations("integrations.menu");
  const { mutate } = useSWRConfig();
  const [busy, setBusy] = useState(false);
  async function run<T>(change: () => Promise<T>) {
    setBusy(true);
    try {
      await change();
    } catch (failure) {
      toast.error(
        failure instanceof Error ? failure.message : t("toggle.failed")
      );
    } finally {
      await mutate(SWR_KEYS.integrations);
      setBusy(false);
    }
  }
  return { busy, run };
}

interface IntegrationMenuProps {
  integration: MemberIntegration;
}

function IntegrationMenu({ integration }: IntegrationMenuProps) {
  const t = useTranslations("integrations.menu");
  const { mutate } = useSWRConfig();
  const { isGlobalHolder } = usePermissionAuthority(Permission.MANAGE_ACTIONS);
  const [sharing, setSharing] = useState(false);
  const [publishing, setPublishing] = useState(false);
  const change = useIntegrationChange();
  const { access } = integration;
  const disconnect =
    (access.installation_policy === "REQUIRED" ||
      access.state === "turned_off") &&
    hasOwnConnection(integration);
  const share = access.can_manage && !access.shared_with_everyone;
  if (!disconnect && !share) return null;

  async function publish() {
    setPublishing(false);
    try {
      await setIntegrationInstallationPolicy(integration.id, "AVAILABLE");
      toast.success(t("publish.done", { name: integration.name }));
      await Promise.all([
        mutate(SWR_KEYS.integrations),
        mutate(SWR_KEYS.adminIntegrations),
      ]);
    } catch (failure) {
      toast.error(
        failure instanceof Error ? failure.message : t("publish.failed")
      );
    }
  }

  const items: DropdownMenuItem[] = [
    ...(disconnect
      ? [
          {
            kind: "action" as const,
            id: "disconnect",
            icon: SvgUnplug,
            title: t("disconnect"),
            disabled: change.busy,
            onSelect: () =>
              void change.run(() => deleteUserConnection(integration.id)),
          },
        ]
      : []),
    ...(share
      ? [
          {
            kind: "action" as const,
            id: "share",
            icon: SvgShare,
            title: t("share"),
            onSelect: () => setSharing(true),
          },
          {
            kind: "action" as const,
            id: "publish",
            icon: SvgOrganization,
            title: t("publish.label"),
            tooltip: isGlobalHolder ? undefined : t("publish.blocked"),
            disabled: !isGlobalHolder,
            onSelect: () => setPublishing(true),
          },
        ]
      : []),
  ];

  return (
    <Section
      width="auto"
      height="auto"
      onClick={(event) => event.stopPropagation()}
    >
      <MoreMenu label={t("label", { name: integration.name })} items={items} />
      {sharing && (
        <ShareIntegrationModal
          integration={integration}
          onClose={() => setSharing(false)}
          onSaved={() => setSharing(false)}
        />
      )}
      {publishing && (
        <GenericConfirmModal
          title={t("publish.confirmTitle", { name: integration.name })}
          message={t("publish.confirmMessage")}
          confirmText={t("publish.label")}
          onClose={() => setPublishing(false)}
          onConfirm={() => void publish()}
        />
      )}
    </Section>
  );
}

/** Install: turns the integration on and, when it needs a sign-in, signs in
 * within the same click. Render `dialog`, and put `focusRef` around the
 * button that calls `install`. */
function useIntegrationInstall(
  integration: MemberIntegration,
  returnPath: string
) {
  const change = useIntegrationChange();
  // In sign_in the integration is already installed and only reconnects. The
  // attempt records whether it installed, since a refresh can change the
  // state before a cancel.
  const installedByAttempt = useRef(false);
  const signIn = useIntegrationConnect(integration, {
    returnPath,
    onBeforeConnect: async () => {
      installedByAttempt.current = integration.access.state === "turn_on";
      if (installedByAttempt.current)
        await setIntegrationEnabled(integration.id, true);
    },
    onConnectFailed: () =>
      installedByAttempt.current
        ? change.run(() => setIntegrationEnabled(integration.id, false))
        : undefined,
  });
  if (connectAction(integration) !== null)
    return {
      install: signIn.connect,
      busy: signIn.busy || change.busy,
      focusRef: signIn.focusRef,
      dialog: signIn.dialog,
    };
  return {
    install: () =>
      void change.run(() => setIntegrationEnabled(integration.id, true)),
    busy: change.busy,
    focusRef: signIn.focusRef,
    dialog: null,
  };
}

interface IntegrationControlProps {
  integration: MemberIntegration;
  returnPath: string;
}

interface InstallButtonProps extends IntegrationControlProps {
  /** Sign in to a Required integration, which is already on. */
  signIn: boolean;
}

/** The Install or Sign in button of an integration's page. */
function InstallButton({
  integration,
  returnPath,
  signIn,
}: InstallButtonProps) {
  const t = useTranslations("integrations.menu");
  const stateCopy = useTranslations("customize.catalog.state");
  const { install, busy, focusRef, dialog } = useIntegrationInstall(
    integration,
    returnPath
  );
  return (
    <>
      <span ref={focusRef} className="contents">
        <InstallToggleButton
          installed={false}
          disabled={busy}
          label={signIn ? stateCopy("signIn") : undefined}
          ariaLabel={
            signIn
              ? stateCopy("signInLabel", { name: integration.name })
              : t("toggle.onLabel", { name: integration.name })
          }
          onClick={install}
        />
      </span>
      {dialog}
    </>
  );
}

interface IntegrationCardControlProps extends IntegrationControlProps {
  state: InstallState;
}

/** The control of an integration's catalog card. */
export function IntegrationCardControl({
  integration,
  state,
  returnPath,
}: IntegrationCardControlProps) {
  const change = useIntegrationChange();
  const { install, busy, focusRef, dialog } = useIntegrationInstall(
    integration,
    returnPath
  );
  return (
    <>
      <span ref={focusRef} className="contents">
        <InstallControl
          state={state}
          name={integration.name}
          disabled={busy || change.busy}
          onInstall={install}
          onUninstall={() =>
            void change.run(() => uninstallIntegration(integration))
          }
        />
      </span>
      {dialog}
    </>
  );
}

interface IntegrationActionsProps {
  integration: MemberIntegration;
}

/** Install, Uninstall and the menu of an integration's page. */
export function IntegrationActions({ integration }: IntegrationActionsProps) {
  const t = useTranslations("integrations.menu");
  const change = useIntegrationChange();
  const state = integrationInstallState(integration);
  return (
    <>
      {/* One action per state: Install, which also replaces an expired
          sign-in the member can renew; Sign in for a Required one; or
          Uninstall for an integration the member has. */}
      {(state === "install" || state === "requiredSignIn") && (
        <InstallButton
          integration={integration}
          returnPath={integrationHref(integration.id)}
          signIn={state === "requiredSignIn"}
        />
      )}
      {state === "installed" && (
        <InstallToggleButton
          installed
          disabled={change.busy}
          ariaLabel={t("toggle.offLabel", { name: integration.name })}
          onClick={() =>
            void change.run(() => uninstallIntegration(integration))
          }
        />
      )}
      <IntegrationMenu integration={integration} />
    </>
  );
}

interface AccessModeProps {
  integration: Pick<MemberIntegration, "auth_mode" | "status">;
}

export function AccessMode({ integration }: AccessModeProps) {
  const t = useTranslations("integrations.accessMode");
  const mode = accessMode(integration);
  if (mode === "none") return t("none");
  return (
    <>
      {t(`${mode}.label`)}
      <IconTooltip
        tooltip={t(`${mode}.tooltip`)}
        aria-label={t(`${mode}.label`)}
      />
    </>
  );
}

interface IntegrationStatusProps {
  integration: MemberIntegration;
}

export function IntegrationStatus({ integration }: IntegrationStatusProps) {
  const t = useTranslations("customize.integrations.row");
  const state = integrationInstallState(integration);
  const problem = integrationSignInProblem(integration);
  const { access, status } = integration;
  if (status.state === "not_set_up") return t("status.notSetUp");
  // A sign-in that does not work says who fixes it: the member with the
  // button that signs in, an Onyx sign-in for one that uses the Onyx login,
  // else an admin. The server's detail is in the tooltip.
  if (problem && state !== "unavailable")
    return t.rich("status.signIn", {
      problem,
      fix:
        connectAction(integration) !== null
          ? state === "requiredSignIn"
            ? "signIn"
            : "install"
          : integration.auth_method === "onyx_login"
            ? problem === "expired"
              ? "onyxAgain"
              : "onyxSso"
            : "admin",
      warning: (chunks) => (
        <>
          <Text color="status-warning-05">{richNodes(chunks)}</Text>
          {status.reason && (
            <IconTooltip
              tooltip={status.reason}
              status="warning"
              aria-label={t("status.why", { problem })}
            />
          )}
        </>
      ),
    });
  if (!isInstalled(state)) return t("status.off");
  const forYou = access.user_choice === true || !access.shared_with_everyone;
  return (
    <Text color="status-success-05">
      {forYou ? t("status.forYou") : t("status.forOrganization")}
    </Text>
  );
}
