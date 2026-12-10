"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import {
  Badge,
  IconTooltip,
  Text,
  type DropdownMenuItem,
} from "@opal/components";
import { Section, toast } from "@opal/layouts";
import { SvgOrganization, SvgShare } from "@opal/icons";
import MoreMenu from "@/sections/customize/MoreMenu";
import { useRequiredBadge } from "@/sections/customize/CustomizeList";
import { setIntegrationAvailability } from "@/lib/integrations/svc";
import type { AuthMode, MemberIntegration } from "@/lib/integrations/types";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import { Permission } from "@/lib/types";
import GenericConfirmModal from "@/sections/modals/GenericConfirmModal";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";
import IntegrationConnectButton, {
  type ConnectableApp,
} from "@/sections/plugins/IntegrationConnectButton";
import ShareIntegrationModal from "@/sections/plugins/ShareIntegrationModal";
import { integrationHref } from "@/lib/customize/paths";

interface IntegrationMenuProps {
  integration: MemberIntegration;
}

function IntegrationMenu({ integration }: IntegrationMenuProps) {
  const t = useTranslations("integrations.menu");
  const { mutate } = useSWRConfig();
  const { isGlobalHolder } = usePermissionAuthority(Permission.MANAGE_ACTIONS);
  const [sharing, setSharing] = useState(false);
  const [publishing, setPublishing] = useState(false);
  const { access } = integration;
  const share = access.can_manage && !access.shared_with_everyone;
  if (!share) return null;

  async function publish() {
    setPublishing(false);
    try {
      await setIntegrationAvailability(integration.id, { state: "available" });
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
    {
      kind: "action",
      id: "share",
      icon: SvgShare,
      title: t("share"),
      onSelect: () => setSharing(true),
    },
    {
      kind: "action",
      id: "publish",
      icon: SvgOrganization,
      title: t("publish.label"),
      tooltip: isGlobalHolder ? undefined : t("publish.blocked"),
      disabled: !isGlobalHolder,
      onSelect: () => setPublishing(true),
    },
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

interface IntegrationCardControlProps {
  /** An integration, or an app of the catalog that the user does not have. */
  target:
    | { integration: MemberIntegration; app?: never }
    | { app: ConnectableApp; integration?: never };
  returnPath: string;
}

/** The control of a catalog card, from the member state: the Required
 * badge, the state, and the one member control (Connect, Disconnect or Set
 * up). The card's line holds the reason. */
export function IntegrationCardControl({
  target,
  returnPath,
}: IntegrationCardControlProps) {
  const stateCopy = useIntegrationStateCopy();
  const access = target.integration
    ? target.integration.access
    : target.app.access;
  const requiredBadge = useRequiredBadge(
    target.integration?.access.required ?? false
  );
  // A user who can set it up gets only Set up, with no state beside it.
  const setUp =
    (target.integration
      ? target.integration.access.can_manage
      : target.app.can_set_up) && stateCopy.needsSetup(access);
  return (
    <Section
      flexDirection="row"
      justifyContent="end"
      alignItems="center"
      width="auto"
      height="auto"
      gap={0.5}
    >
      {requiredBadge && <Badge {...requiredBadge} />}
      {access.state !== "not_connected" && !setUp && (
        <Text
          font="secondary-action"
          color={stateCopy.memberColor(access.state)}
          wordWrap="whitespace-nowrap"
        >
          {stateCopy.memberLabel(access.state)}
        </Text>
      )}
      <IntegrationConnectButton
        {...target}
        returnPath={returnPath}
        size="sm"
        iconOnly
        allowDisconnect
        hideReason
      />
    </Section>
  );
}

interface IntegrationActionsProps {
  integration: MemberIntegration;
}

/** Connect or Disconnect, and the menu of an integration's page. */
export function IntegrationActions({ integration }: IntegrationActionsProps) {
  return (
    <>
      <IntegrationConnectButton
        integration={integration}
        returnPath={integrationHref(integration.id)}
        prominence="primary"
        allowDisconnect
        hideReason
      />
      <IntegrationMenu integration={integration} />
    </>
  );
}

interface AccessModeProps {
  integration: Pick<MemberIntegration, "auth_mode" | "status">;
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

/** The member state of an integration and why, as one line. */
export function IntegrationStatus({ integration }: IntegrationStatusProps) {
  const stateCopy = useIntegrationStateCopy();
  const { access } = integration;
  const reason = stateCopy.memberReason(access);
  const serviceMessage = stateCopy.serviceMessage(access);
  return (
    <Section gap={0.5} alignItems="start" height="auto">
      <Text
        as="p"
        font="main-ui-body"
        color={stateCopy.memberColor(access.state)}
      >
        {stateCopy.memberLabel(access.state)}
      </Text>
      {reason && (
        <Section
          flexDirection="row"
          justifyContent="start"
          alignItems="center"
          gap={0.25}
          height="auto"
        >
          <Text as="p" font="secondary-body" color="text-03">
            {reason}
          </Text>
          {serviceMessage && (
            <IconTooltip
              tooltip={serviceMessage}
              status="warning"
              aria-label={serviceMessage}
            />
          )}
        </Section>
      )}
    </Section>
  );
}
