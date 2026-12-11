"use client";

import { useTranslations } from "next-intl";
import { Badge, IconTooltip, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { useRequiredBadge } from "@/sections/customize/CustomizeList";
import type { AuthMode, MemberIntegration } from "@/lib/integrations/types";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";
import IntegrationConnectButton, {
  type CatalogEntryTarget,
} from "@/sections/plugins/IntegrationConnectButton";
import { integrationHref } from "@/lib/customize/paths";

interface IntegrationCardControlProps {
  /** An integration, or a catalog entry that the user can set up. */
  target:
    | { integration: MemberIntegration; entry?: never }
    | { entry: CatalogEntryTarget; integration?: never };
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
  const requiredBadge = useRequiredBadge(
    target.integration?.access.required ?? false
  );
  const access = target.integration?.access;
  // A user who can set it up gets only Set up, with no state beside it.
  const setUp = target.integration
    ? target.integration.access.can_manage &&
      stateCopy.needsSetup(target.integration.access)
    : target.entry.can_set_up;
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
      {access && access.state !== "not_connected" && !setUp && (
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

/** Connect or Disconnect on an integration's page. */
export function IntegrationActions({ integration }: IntegrationActionsProps) {
  return (
    <IntegrationConnectButton
      integration={integration}
      returnPath={integrationHref(integration.id)}
      prominence="primary"
      allowDisconnect
      hideReason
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
          <Text
            as="p"
            font="secondary-body"
            color={stateCopy.memberReasonColor(access.reason)}
          >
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
