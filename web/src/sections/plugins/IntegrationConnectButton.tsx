"use client";

import { useCallback } from "react";
import { isFixtureId } from "@/lib/dev/fixtureIds";
import { useTranslations } from "next-intl";
import { Button, type ButtonProps } from "@opal/components";
import { IconLoader } from "@opal/loaders";
import { SvgPlus, SvgSettings } from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import type { ContainerSizeVariants } from "@opal/types";
import { setUpCatalogEntryHref } from "@/lib/customize/paths";
import { canConnect, signsInAgain } from "@/lib/integrations/connect";
import {
  useIntegrationConnect,
  type IntegrationConnectOptions,
} from "@/lib/integrations/hooks";
import type {
  CatalogIntegrationView,
  MemberIntegration,
} from "@/lib/integrations/types";
import { integrationDetailHref } from "@/lib/integrations/utils";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";
import MemberReasonText from "@/sections/integrations/MemberReasonText";
import IntegrationCredentialsModal from "@/sections/plugins/IntegrationCredentialsModal";

/** A catalog entry to set up. */
export type CatalogEntryTarget = Pick<
  CatalogIntegrationView,
  "key" | "name" | "can_set_up"
>;

/** Whether the user connects a catalog entry as their own integration: a
 * member who may set it up, not a manager, who sets it up for the
 * organization. Its setup page in Customize creates the integration and
 * signs in, in one step. */
export function useConnectsEntryPersonally(): (
  entry: Pick<CatalogEntryTarget, "can_set_up">
) => boolean {
  const { isGlobalHolder, isScopedManager } = usePermissionAuthority(
    Permission.MANAGE_ACTIONS
  );
  const manager = isGlobalHolder || isScopedManager;
  return useCallback((entry) => entry.can_set_up && !manager, [manager]);
}

/** What the control shows: an integration, or a catalog entry that a
 * manager sets up first, or that a member connects as their own. */
type ConnectTarget =
  | { integration: MemberIntegration; entry?: never }
  | { entry: CatalogEntryTarget; integration?: never };

type IntegrationConnectButtonProps = ConnectTarget &
  IntegrationConnectOptions & {
    /** Show nothing, not the reason line, when only an admin can help: the
     * surface shows the reason elsewhere. */
    hideReason?: boolean;
    /** Size of each button. Default: "md". */
    size?: ContainerSizeVariants;
    /** Prominence of Connect. Default: "secondary". */
    prominence?: ButtonProps["prominence"];
    /** Connect as an icon with the label in a tooltip, as the install
     * action of the Skills and Plugins cards. */
    iconOnly?: boolean;
    /** Label Connect as Reconnect. Default: the member state says that the
     * user signs in again (`signsInAgain`). */
    reconnect?: boolean;
  };

/** The member control of an integration or a catalog entry on a card, row
 * or prompt, from its member state: Connect when it is not connected and
 * Connect can fix it, else the server's reason, or Set up for a user who can
 * set it up where a member would ask an admin. A connected integration has
 * none here: Disconnect is in the card menu and the page header. */
export default function IntegrationConnectButton({
  hideReason = false,
  size = "md",
  prominence = "secondary",
  iconOnly = false,
  reconnect,
  ...props
}: IntegrationConnectButtonProps) {
  const t = useTranslations("plugins.member.connection");
  const setUpCopy = useTranslations("admin.integrations.catalog");
  const stateCopy = useIntegrationStateCopy();
  const navigation = useNavigation();
  const { returnPath, onConnected, onConnectFailed, onRedirect } = props;
  const { integration } = props;
  const { busy, connect, focusRef, credentials } = useIntegrationConnect(
    integration,
    { returnPath, onConnected, onConnectFailed, onRedirect }
  );
  const connectsPersonally = useConnectsEntryPersonally();
  const personalEntry =
    props.entry !== undefined && connectsPersonally(props.entry);
  const name = props.integration ? props.integration.name : props.entry.name;
  const setUpHref = props.integration
    ? integrationDetailHref(props.integration.id, "configuration")
    : setUpCatalogEntryHref(
        props.entry.key,
        personalEntry ? "customize" : "admin"
      );
  const setUpButton = (
    <Button
      size={size}
      prominence="secondary"
      icon={SvgSettings}
      aria-label={setUpCopy("setUpLabel", { name })}
      onClick={(event) => {
        event.stopPropagation();
        navigation.go(setUpHref);
      }}
    >
      {setUpCopy("setUp")}
    </Button>
  );

  // A catalog entry gives nobody anything until someone sets it up. A
  // member connects it as their own.
  if (!integration) {
    if (personalEntry)
      return (
        <Button
          size={size}
          prominence={iconOnly ? "tertiary" : prominence}
          icon={SvgPlus}
          aria-label={t("connect.ariaLabel", { name })}
          tooltip={iconOnly ? t("connect.ariaLabel", { name }) : undefined}
          onClick={(event) => {
            event.stopPropagation();
            navigation.go(setUpHref);
          }}
        >
          {iconOnly ? undefined : t("connect.label")}
        </Button>
      );
    if (props.entry.can_set_up) return setUpButton;
    return hideReason ? null : (
      <MemberReasonText
        access={{ state: "not_available", reason: "not_set_up" }}
      />
    );
  }
  const { access } = integration;
  if (!canConnect(integration)) {
    if (access.can_manage && stateCopy.needsSetup(access)) return setUpButton;
    return hideReason ? null : <MemberReasonText access={access} />;
  }
  if (access.state === "connected") return null;
  const connectCopy =
    (reconnect ?? signsInAgain(access)) ? "reconnect" : "connect";
  return (
    <>
      <span ref={focusRef} className="contents">
        <Button
          size={size}
          prominence={iconOnly ? "tertiary" : prominence}
          icon={busy ? IconLoader : SvgPlus}
          disabled={busy || isFixtureId(integration.id)}
          aria-label={t(`${connectCopy}.ariaLabel`, { name })}
          tooltip={
            iconOnly ? t(`${connectCopy}.ariaLabel`, { name }) : undefined
          }
          onClick={(event) => {
            event.stopPropagation();
            connect();
          }}
        >
          {iconOnly ? undefined : t(`${connectCopy}.label`)}
        </Button>
      </span>
      {credentials && <IntegrationCredentialsModal {...credentials} />}
    </>
  );
}
