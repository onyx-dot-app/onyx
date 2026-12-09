"use client";

import { useRef, useState } from "react";
import { useTranslations } from "next-intl";
import InstallToggleButton from "@/sections/customize/InstallToggleButton";
import { useSWRConfig } from "swr";
import { Tooltip, type DropdownMenuItem } from "@opal/components";
import { Section, toast } from "@opal/layouts";
import { SvgOrganization, SvgShare, SvgUnplug } from "@opal/icons";
import MoreMenu from "@/sections/customize/MoreMenu";
import { integrationGroup } from "@/lib/customize/integrations";
import { integrationHref } from "@/lib/customize/paths";
import { connectAction } from "@/lib/integrations/connect";
import {
  deleteUserConnection,
  setIntegrationEnabled,
  setIntegrationInstallationPolicy,
} from "@/lib/integrations/svc";
import type { MemberIntegration } from "@/lib/integrations/types";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import { Permission } from "@/lib/types";
import GenericConfirmModal from "@/sections/modals/GenericConfirmModal";
import IntegrationConnectButton from "@/sections/plugins/IntegrationConnectButton";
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

function canUninstall(integration: MemberIntegration): boolean {
  const { state, installation_policy } = integration.access;
  return (
    installation_policy !== "REQUIRED" &&
    (state === "on" || state === "sign_in")
  );
}

function hasOwnConnection(integration: MemberIntegration): boolean {
  const { state } = integration.status;
  return (
    integration.auth_mode === "individual" &&
    (state === "connected" || state === "needs_reconnect")
  );
}

async function uninstall(integration: MemberIntegration): Promise<void> {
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

interface InstallButtonProps {
  integration: MemberIntegration;
  returnPath: string;
}

function InstallButton({ integration, returnPath }: InstallButtonProps) {
  const t = useTranslations("integrations.menu");
  const change = useIntegrationChange();
  const label = {
    text: t("toggle.on"),
    ariaLabel: t("toggle.onLabel", { name: integration.name }),
  };

  // In sign_in the integration is already installed and only connects. The
  // attempt records whether it installed, since a refresh can change the
  // state before a cancel. A ref holds it for the callbacks of the click
  // that started the attempt; the state keeps the label for its length.
  const installedByAttempt = useRef(false);
  const [installing, setInstalling] = useState(false);
  function setAttemptInstalls(installs: boolean) {
    installedByAttempt.current = installs;
    setInstalling(installs);
  }
  if (connectAction(integration) !== null)
    return (
      <IntegrationConnectButton
        integration={integration}
        returnPath={returnPath}
        label={
          installing || integration.access.state === "turn_on"
            ? label
            : undefined
        }
        size="lg"
        prominence="primary"
        onBeforeConnect={async () => {
          setAttemptInstalls(integration.access.state === "turn_on");
          if (installedByAttempt.current)
            await setIntegrationEnabled(integration.id, true);
        }}
        onConnected={() => setAttemptInstalls(false)}
        onConnectFailed={async () => {
          if (!installedByAttempt.current) return;
          await change.run(() => setIntegrationEnabled(integration.id, false));
          setAttemptInstalls(false);
        }}
      />
    );

  return (
    <InstallToggleButton
      installed={false}
      disabled={change.busy}
      ariaLabel={label.ariaLabel}
      onClick={() =>
        void change.run(() => setIntegrationEnabled(integration.id, true))
      }
    />
  );
}

interface IntegrationActionsProps {
  integration: MemberIntegration;
}

/** Install, Uninstall and the menu of an integration's page. */
export function IntegrationActions({ integration }: IntegrationActionsProps) {
  const t = useTranslations("integrations.menu");
  const change = useIntegrationChange();
  const group = integrationGroup(integration);
  return (
    <>
      {(group === "available" ||
        (group === "on" && connectAction(integration) !== null)) && (
        <InstallButton
          integration={integration}
          returnPath={integrationHref(integration.id)}
        />
      )}
      {group === "on" && canUninstall(integration) && (
        <InstallToggleButton
          installed
          disabled={change.busy}
          ariaLabel={t("toggle.offLabel", { name: integration.name })}
          onClick={() => void change.run(() => uninstall(integration))}
        />
      )}
      <IntegrationMenu integration={integration} />
    </>
  );
}

interface AccessModeProps {
  integration: Pick<MemberIntegration, "auth_mode">;
}

export function AccessMode({ integration }: AccessModeProps) {
  const t = useTranslations("integrations.accessMode");
  const mode = integration.auth_mode;
  if (mode === "none") return t("none");
  return <DottedTip tip={t(`${mode}.tooltip`)}>{t(`${mode}.label`)}</DottedTip>;
}

interface DottedTipProps {
  tip: string;
  children: React.ReactNode;
}

function DottedTip({ tip, children }: DottedTipProps) {
  return (
    <Tooltip tooltip={tip} side="top">
      <span className="underline decoration-dotted underline-offset-2">
        {children}
      </span>
    </Tooltip>
  );
}

interface IntegrationStatusProps {
  integration: MemberIntegration;
}

export function IntegrationStatus({ integration }: IntegrationStatusProps) {
  const t = useTranslations("customize.integrations.row");
  const group = integrationGroup(integration);
  const { access, auth_mode } = integration;
  if (integration.status.state === "not_set_up") return t("status.notSetUp");
  if (group !== "on") return t("status.off");
  if (connectAction(integration) !== null) return t("status.signIn");
  const forYou = access.user_choice === true || !access.shared_with_everyone;
  return (
    <>
      <span className="text-status-success-05">
        {forYou ? t("status.forYou") : t("status.forOrganization")}
      </span>
      {auth_mode !== "none" &&
        t.rich(`using.${auth_mode}.label`, {
          access: (chunks) => (
            <DottedTip tip={t(`using.${auth_mode}.tooltip`)}>
              {chunks}
            </DottedTip>
          ),
        })}
    </>
  );
}
