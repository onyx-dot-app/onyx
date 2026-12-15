"use client";

import { useFormatter, useTranslations } from "next-intl";
import { Button, IconTooltip, Text, type ButtonProps } from "@opal/components";
import { Section } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { SvgPlus, SvgSettings, SvgUnplug, SvgXCircle } from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import type { ContainerSizeVariants } from "@opal/types";
import { setUpCatalogEntryHref } from "@/lib/customize/paths";
import { connectStep } from "@/lib/integrations/connect";
import {
  useIntegrationConnect,
  useIntegrationDisconnect,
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

/** What the control shows: an integration, or a catalog entry that a
 * manager sets up first. */
type ConnectTarget =
  | { integration: MemberIntegration; entry?: never }
  | { entry: CatalogEntryTarget; integration?: never };

/** "Used by" in place of Disconnect, while an installed plugin needs the
 * integration. */
export function UsedByText({ plugins }: { plugins: string[] }) {
  const t = useTranslations("plugins.member.connection");
  const format = useFormatter();
  const names = format.list(plugins);
  return (
    <Section
      flexDirection="row"
      justifyContent="end"
      alignItems="center"
      width="auto"
      height="auto"
      gap={0.25}
    >
      <Text font="secondary-body" color="text-03" wordWrap="whitespace-nowrap">
        {t("usedBy", { plugins: names })}
      </Text>
      <IconTooltip
        tooltip={t("usedByTooltip", { plugins: names })}
        aria-label={t("usedByTooltip", { plugins: names })}
      />
    </Section>
  );
}

type IntegrationConnectButtonProps = ConnectTarget &
  IntegrationConnectOptions & {
    /** Show Disconnect for a connected integration that is not Required. */
    allowDisconnect?: boolean;
    /** Show nothing, not the reason line, when only an admin can help: the
     * surface shows the reason elsewhere. */
    hideReason?: boolean;
    /** Size of each button. Default: "md". */
    size?: ContainerSizeVariants;
    /** In a page header: the header's default button size, and a neutral
     * Disconnect beside the red Delete. */
    header?: boolean;
    /** Prominence of Connect. Default: "secondary". */
    prominence?: ButtonProps["prominence"];
    /** Connect as an icon with the label in a tooltip, as the install
     * action of the Skills and Plugins cards. */
    iconOnly?: boolean;
  };

/** The one member control of an integration or a catalog entry on every
 * surface, from its member state: Connect when it is not connected and
 * Connect can fix it, else the server's reason; Disconnect when it is
 * connected and not Required, or "Used by" while an installed plugin needs
 * it; else the reason line, or Set up for a user who can set it up where a
 * member would ask an admin. */
export default function IntegrationConnectButton({
  allowDisconnect = false,
  hideReason = false,
  size: sizeProp = "md",
  header = false,
  prominence = "secondary",
  iconOnly = false,
  ...props
}: IntegrationConnectButtonProps) {
  const size = header ? undefined : sizeProp;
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
  const { disconnecting, disconnect } = useIntegrationDisconnect(integration);
  const manageAuthority = usePermissionAuthority(Permission.MANAGE_ACTIONS);
  const name = props.integration ? props.integration.name : props.entry.name;
  const setUpHref = props.integration
    ? integrationDetailHref(props.integration.id, "configuration")
    : // A member sets up their own integration in Customize.
      setUpCatalogEntryHref(
        props.entry.key,
        manageAuthority.isGlobalHolder || manageAuthority.isScopedManager
          ? "admin"
          : "customize"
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

  // A catalog entry gives nobody anything until someone sets it up.
  if (!integration) {
    if (props.entry.can_set_up) return setUpButton;
    return hideReason ? null : (
      <MemberReasonText
        access={{ state: "not_available", reason: "not_set_up" }}
      />
    );
  }
  const { access } = integration;
  // Connect cannot fix every connection, so such a row has only its reason.
  if (
    access.state === "not_available" ||
    (access.state === "not_connected" && connectStep(integration) === null)
  ) {
    if (access.can_manage && stateCopy.needsSetup(access)) return setUpButton;
    return hideReason ? null : <MemberReasonText access={access} />;
  }
  if (access.state === "connected") {
    if (!allowDisconnect || access.required) return null;
    // An installed plugin that needs the integration keeps it connected:
    // Disconnect comes back once no installed plugin needs it.
    if (integration.used_by_plugins.length > 0)
      return <UsedByText plugins={integration.used_by_plugins} />;
    return (
      <Button
        size={size}
        variant={header ? "default" : "danger"}
        prominence="secondary"
        icon={disconnecting ? IconLoader : header ? SvgUnplug : SvgXCircle}
        disabled={disconnecting}
        aria-label={t("disconnect.ariaLabel", { name })}
        onClick={(event) => {
          event.stopPropagation();
          disconnect();
        }}
      >
        {t("disconnect.label")}
      </Button>
    );
  }
  return (
    <>
      <span ref={focusRef} className="contents">
        <Button
          size={size}
          prominence={iconOnly ? "tertiary" : prominence}
          icon={busy ? IconLoader : SvgPlus}
          disabled={busy}
          aria-label={t("connect.ariaLabel", { name })}
          tooltip={iconOnly ? t("connect.ariaLabel", { name }) : undefined}
          onClick={(event) => {
            event.stopPropagation();
            connect();
          }}
        >
          {iconOnly ? undefined : t("connect.label")}
        </Button>
      </span>
      {credentials && <IntegrationCredentialsModal {...credentials} />}
    </>
  );
}
