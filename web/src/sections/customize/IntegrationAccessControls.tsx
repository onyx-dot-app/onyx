"use client";

import { useTranslations } from "next-intl";
import { IconTooltip, Text, type DropdownMenuItem } from "@opal/components";
import { SvgOrganization, SvgSettings, SvgUnplug } from "@opal/icons";
import { Section } from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import type { Placement } from "@/lib/customize/placement";
import { hasPermission } from "@/lib/permissions/utils";
import { useUser } from "@/providers/UserProvider";
import { canConnect } from "@/lib/integrations/connect";
import {
  useIntegrationConnect,
  useIntegrationDisconnect,
  useOwnsPrivateIntegration,
} from "@/lib/integrations/hooks";
import {
  integrationDetailHref,
  integrationSectionHref,
} from "@/lib/integrations/utils";
import { RowControl } from "@/sections/customize/PlacementRow";
import type { MemberIntegration } from "@/lib/integrations/types";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";
import MemberReasonText from "@/sections/integrations/MemberReasonText";
import IntegrationAdminMenu from "@/sections/integrations/IntegrationAdminMenu";
import IntegrationCredentialsModal, {
  type CredentialsVerb,
} from "@/sections/plugins/IntegrationCredentialsModal";

/** The verb of an integration's Connect, as its row names it: Reconnect a
 * sign-in that broke, Finish setup of the user's own integration. */
export function connectVerb(placement: Placement | null): CredentialsVerb {
  return placement?.primary === "reconnect" ||
    placement?.primary === "finishSetup"
    ? placement.primary
    : "connect";
}

/** The "…" items of an integration that its row and its page share, each
 * null where it does not apply: Move to organization (the user's own
 * private integration) or Manage in Admin (the organization's), for a user
 * who manages it, and Disconnect where the user can disconnect it.
 * `opensInAdmin`: the integration's admin page lets the user change it, so
 * its page's gear is Manage in Admin. That is the organization's
 * integration the user manages, or the user's own private one for a user
 * who opens the admin integrations. */
export function useIntegrationMenuItems(
  integration: MemberIntegration | undefined,
  placement: Placement | null,
  disconnection: ReturnType<typeof useIntegrationDisconnect>
): {
  move: DropdownMenuItem | null;
  admin: DropdownMenuItem | null;
  disconnect: DropdownMenuItem | null;
  opensInAdmin: boolean;
} {
  const t = useTranslations("customize.catalog.placement");
  const headerCopy = useTranslations("customize.detail.header");
  const shareCopy = useTranslations("skills.modals.share");
  const connectionCopy = useTranslations("plugins.member.connection");
  const navigation = useNavigation();
  const ownsPrivate = useOwnsPrivateIntegration(integration);
  const { adminCapabilities } = useUser();
  const manages = integration?.access.can_manage ?? false;
  const id = integration?.id ?? 0;
  const { disconnecting, disconnect } = disconnection;
  return {
    // Who gets an integration is set in its admin Access section.
    move:
      manages && ownsPrivate
        ? {
            kind: "action",
            id: "move",
            icon: SvgOrganization,
            title: shareCopy("moveButton.label"),
            onSelect: () => navigation.go(integrationSectionHref(id, "access")),
          }
        : null,
    admin:
      manages && !ownsPrivate
        ? {
            kind: "action",
            id: "admin",
            icon: SvgSettings,
            title: headerCopy("manageInAdmin"),
            onSelect: () => navigation.go(integrationDetailHref(id)),
          }
        : null,
    // A Required integration cannot be disconnected: the item says why.
    disconnect: placement?.notes.some((note) => note.kind === "required")
      ? {
          kind: "action",
          id: "disconnect",
          icon: SvgUnplug,
          title: connectionCopy("disconnect.label"),
          disabled: true,
          tooltip: t("requiredByOrganization", { kind: "integration" }),
          onSelect: () => undefined,
        }
      : placement?.removable
        ? {
            kind: "action",
            id: "disconnect",
            icon: SvgUnplug,
            title: connectionCopy("disconnect.label"),
            disabled: disconnecting,
            onSelect: disconnect,
          }
        : null,
    opensInAdmin: ownsPrivate
      ? hasPermission(
          adminCapabilities,
          ADMIN_ROUTES.INTEGRATIONS.requiredPermission
        )
      : manages,
  };
}

interface IntegrationRowControlProps {
  /** The row's id, as on its card. */
  id: string;
  integration: MemberIntegration;
  placement: Placement;
  /** Where a sign-in that continues in this tab returns. */
  returnPath: string;
}

/** The controls of an integration's row on the Integrations tab: Connect
 * as a "+" in From your organization, Reconnect or Finish setup in Your
 * integrations, and main's "…" menu of an integration
 * (`IntegrationAdminMenu`) with the shared items and Delete, except where
 * the row's action takes its place. */
export function IntegrationRowControl({
  id,
  integration,
  placement,
  returnPath,
}: IntegrationRowControlProps) {
  const { busy, connect, focusRef, credentials } = useIntegrationConnect(
    integration,
    { returnPath }
  );
  const disconnection = useIntegrationDisconnect(integration);
  const ownsPrivate = useOwnsPrivateIntegration(integration);
  const { move, admin, disconnect } = useIntegrationMenuItems(
    integration,
    placement,
    disconnection
  );
  const extraItems = [move ?? admin, disconnect].filter(
    (item): item is DropdownMenuItem => item !== null
  );
  const canAct = placement.primary !== null && canConnect(integration);
  return (
    <>
      <span ref={focusRef} className="contents">
        <RowControl
          id={id}
          name={integration.name}
          verb="connect"
          placement={placement}
          onPrimary={canAct ? connect : undefined}
          menu={
            <IntegrationAdminMenu
              integration={{ ...integration, can_delete: ownsPrivate }}
              own
              extraItems={extraItems}
            />
          }
          disabled={busy || disconnection.disconnecting}
        />
      </span>
      {disconnection.modal}
      {credentials && (
        <IntegrationCredentialsModal
          {...credentials}
          verb={connectVerb(placement)}
        />
      )}
    </>
  );
}

type AccessModeIntegration = Pick<
  MemberIntegration,
  "auth_mode" | "auth_method" | "status"
>;

interface AccessModeProps {
  integration: AccessModeIntegration;
}

/** The account the user's calls use. A migrated custom app in individual
 * mode can call with the organization account. */
function accessMode(
  integration: AccessModeIntegration
): "none" | "shared" | "yourKey" | "yourAccount" {
  if (
    integration.auth_mode === "individual" &&
    !integration.status.uses_organization_connection
  )
    return integration.auth_method === "api_key" ? "yourKey" : "yourAccount";
  return integration.auth_mode === "none" ? "none" : "shared";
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
          <MemberReasonText access={access} />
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
