"use client";

import { useFormatter, useTranslations } from "next-intl";
import { Badge, Button, IconTooltip, Text } from "@opal/components";
import { SvgPlus, SvgUnplug } from "@opal/icons";
import { Section } from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
import { integrationHref, setUpCatalogEntryHref } from "@/lib/customize/paths";
import { useCanDeleteIntegration } from "@/lib/integrations/hooks";
import IntegrationAdminMenu from "@/sections/integrations/IntegrationAdminMenu";
import { useRequiredBadge } from "@/sections/customize/CustomizeList";
import type {
  AuthMode,
  CatalogEntry,
  MemberIntegration,
} from "@/lib/integrations/types";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";
import MemberReasonText from "@/sections/integrations/MemberReasonText";
import IntegrationConnectButton, {
  useIntegrationDisconnect,
} from "@/sections/plugins/IntegrationConnectButton";

interface CatalogEntryCardControlProps {
  entry: Pick<CatalogEntry, "key" | "name">;
}

/** The plus of a catalog card, as Connect on the card of an integration
 * that is not connected: it opens the setup page, as the card does. */
export function CatalogEntryCardControl({
  entry,
}: CatalogEntryCardControlProps) {
  const t = useTranslations("admin.integrations.catalog");
  const navigation = useNavigation();
  const label = t("setUpLabel", { name: entry.name });
  return (
    <Button
      size="sm"
      prominence="tertiary"
      icon={SvgPlus}
      aria-label={label}
      tooltip={label}
      {...navigation.linkTo(setUpCatalogEntryHref(entry.key, "customize"))}
    />
  );
}

interface IntegrationCardControlProps {
  integration: MemberIntegration;
  returnPath: string;
}

/** The control of an integration card, from the member state: the Required
 * badge, the main action while the integration is not connected (Connect or
 * Set up), and the "…" menu with Disconnect and Delete. The card shows
 * Connected beside the name, and its line holds the reason. */
export function IntegrationCardControl({
  integration,
  returnPath,
}: IntegrationCardControlProps) {
  const stateCopy = useIntegrationStateCopy();
  const { access } = integration;
  const requiredBadge = useRequiredBadge(access.required);
  // A user who can set it up gets only Set up, with no state beside it.
  const setUp = access.can_manage && stateCopy.needsSetup(access);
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
      {access.state === "not_available" && !setUp && (
        <Text
          font="secondary-action"
          color={stateCopy.memberColor(access.state)}
          wordWrap="whitespace-nowrap"
        >
          {stateCopy.memberLabel(access.state)}
        </Text>
      )}
      {access.state !== "connected" && (
        <IntegrationConnectButton
          integration={integration}
          returnPath={returnPath}
          size="sm"
          iconOnly
          hideReason
        />
      )}
      <IntegrationCardMenu integration={integration} />
    </Section>
  );
}

/** The "…" menu of an integration card, as on a plugin card: Disconnect
 * while connected and not Required, and Delete with the detail page's
 * rules. A card with neither gets no menu. */
function IntegrationCardMenu({
  integration,
}: {
  integration: MemberIntegration;
}) {
  const t = useTranslations("plugins.member.connection");
  const format = useFormatter();
  const navigation = useNavigation();
  const canDelete = useCanDeleteIntegration(integration);
  const { disconnecting, disconnect } = useIntegrationDisconnect(integration);
  const { access } = integration;
  const canDisconnect = access.state === "connected" && !access.required;
  if (!canDisconnect && !canDelete) return null;
  // An installed plugin that needs the integration keeps it connected.
  const usedBy =
    integration.used_by_plugins.length > 0
      ? t("usedByTooltip", {
          plugins: format.list(integration.used_by_plugins),
        })
      : undefined;
  return (
    <IntegrationAdminMenu
      integration={{ ...integration, can_delete: canDelete }}
      own={!access.can_manage}
      onOpen={() => navigation.go(integrationHref(integration.id))}
      extraItems={
        canDisconnect
          ? [
              {
                kind: "action",
                id: "disconnect",
                icon: SvgUnplug,
                title: t("disconnect.label"),
                disabled: disconnecting || usedBy !== undefined,
                tooltip: usedBy,
                onSelect: disconnect,
              },
            ]
          : []
      }
    />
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
