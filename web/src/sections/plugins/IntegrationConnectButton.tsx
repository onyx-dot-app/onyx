"use client";

import { useRef, useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import { Button, IconTooltip, Text, type ButtonProps } from "@opal/components";
import { Section, toast } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { SvgPlus, SvgSettings, SvgUnplug, SvgXCircle } from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import type { ContainerSizeVariants } from "@opal/types";
import { useSWRConfig } from "swr";
import { setUpCatalogEntryHref } from "@/lib/customize/paths";
import {
  connectStep,
  connectWithOAuth,
  RedirectRefusedError,
} from "@/lib/integrations/connect";
import {
  deleteUserConnection,
  setIntegrationEnabled,
  startUserOAuth,
} from "@/lib/integrations/svc";
import type { CatalogEntry, MemberIntegration } from "@/lib/integrations/types";
import { integrationDetailHref } from "@/lib/integrations/utils";
import { isSilentOAuthOutcome, oauthFailureDetail } from "@/lib/oauth/launch";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import { Permission } from "@/lib/types";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";
import MemberReasonText from "@/sections/integrations/MemberReasonText";
import IntegrationCredentialsModal from "@/sections/plugins/IntegrationCredentialsModal";

/** A catalog entry to set up. */
export type CatalogEntryTarget = Pick<
  CatalogEntry,
  "key" | "name" | "can_set_up"
>;

/** What the control shows: an integration, or a catalog entry that a
 * manager sets up first. */
type ConnectTarget =
  | { integration: MemberIntegration; entry?: never }
  | { entry: CatalogEntryTarget; integration?: never };

interface ConnectOptions {
  /** Where the OAuth callback returns when no waiting tab closes it. */
  returnPath: string;
  onConnected?: () => void;
  /** Called when a connect attempt fails or is abandoned. The attempt stays
   * busy until a returned promise settles. */
  onConnectFailed?: () => void | Promise<void>;
  /** Called before a blocked popup moves the sign-in to this tab. Returns
   * false to stay on the page. */
  onRedirect?: () => boolean | void;
}

/** Connect: the user's own sign-in when the integration needs one (OAuth in
 * a new tab, or the API key form), which also turns it on for the user;
 * else it turns the integration on. A turn-on that leaves the integration
 * not connected takes the failed path with the server's reason. Render `dialog`, and put `focusRef` on the element around the
 * button that calls `connect`; focus returns to it when the form closes. */
export function useIntegrationConnect(
  integration: MemberIntegration | undefined,
  { returnPath, onConnected, onConnectFailed, onRedirect }: ConnectOptions
) {
  const t = useTranslations("plugins.member.connection");
  const stateCopy = useIntegrationStateCopy();
  const { mutate } = useSWRConfig();
  const [busy, setBusy] = useState(false);
  const [credentialsOpen, setCredentialsOpen] = useState(false);
  const focusRef = useRef<HTMLSpanElement>(null);
  const name = integration?.name ?? "";

  async function refresh() {
    await mutate(SWR_KEYS.integrations);
  }

  async function connected() {
    toast.success(t("connected", { name }));
    await refresh();
    onConnected?.();
  }

  async function failed() {
    await onConnectFailed?.();
    await refresh();
  }

  async function connect() {
    const step = integration && connectStep(integration);
    if (!integration || !step) return;
    setBusy(true);
    try {
      if (step === "turn_on") {
        const updated = await setIntegrationEnabled(integration.id, true);
        if (updated.access.state === "connected") await connected();
        else {
          toast.error(stateCopy.memberReason(updated.access) ?? t("failed"));
          await failed();
        }
      } else if (integration.auth_method === "api_key") {
        setCredentialsOpen(true);
      } else {
        // The sign-in tab opens inside the click, so a popup blocker does
        // not stop it.
        const result = await connectWithOAuth(
          (path) => startUserOAuth(integration.id, path),
          returnPath,
          onRedirect
        );
        if (result === "connected") await connected();
      }
    } catch (error) {
      if (error instanceof RedirectRefusedError)
        toast.error(t("redirectRefused", { name }));
      else if (!isSilentOAuthOutcome(error))
        toast.error(
          oauthFailureDetail(error)?.description ??
            (error instanceof Error && error.message
              ? error.message
              : t("failed"))
        );
      await failed();
    } finally {
      setBusy(false);
    }
  }

  return {
    busy,
    connect: () => void connect(),
    focusRef,
    dialog: credentialsOpen && integration && (
      <IntegrationCredentialsModal
        integration={integration}
        onClose={() => {
          setCredentialsOpen(false);
          setBusy(true);
          void failed().finally(() => {
            setBusy(false);
            window.requestAnimationFrame(() =>
              focusRef.current?.querySelector("button")?.focus()
            );
          });
        }}
        onConnected={() => {
          setCredentialsOpen(false);
          void connected();
        }}
      />
    ),
  };
}

/** Disconnect: the server turns the integration off for the user and
 * deletes the user's own sign-in. */
export function useIntegrationDisconnect(
  integration: MemberIntegration | undefined
) {
  const t = useTranslations("plugins.member.connection");
  const { mutate } = useSWRConfig();
  const [disconnecting, setDisconnecting] = useState(false);
  async function disconnect() {
    if (!integration) return;
    setDisconnecting(true);
    try {
      await deleteUserConnection(integration.id);
      toast.success(t("disconnected", { name: integration.name }));
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : t("disconnectFailed")
      );
    } finally {
      await mutate(SWR_KEYS.integrations);
      setDisconnecting(false);
    }
  }
  return { disconnecting, disconnect: () => void disconnect() };
}

type IntegrationConnectButtonProps = ConnectTarget &
  ConnectOptions & {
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
  const format = useFormatter();
  const setUpCopy = useTranslations("admin.integrations.catalog");
  const stateCopy = useIntegrationStateCopy();
  const navigation = useNavigation();
  const { returnPath, onConnected, onConnectFailed, onRedirect } = props;
  const { integration } = props;
  const { busy, connect, focusRef, dialog } = useIntegrationConnect(
    integration,
    { returnPath, onConnected, onConnectFailed, onRedirect }
  );
  const { disconnecting, disconnect } = useIntegrationDisconnect(integration);
  const manageAuthority = usePermissionAuthority(Permission.MANAGE_ACTIONS);
  const name = props.integration ? props.integration.name : props.entry.name;
  const setUpHref = props.integration
    ? integrationDetailHref(props.integration.id, "configuration")
    : // A member sets up their own integration in Customize, never in the
      // admin panel.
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
    if (integration.used_by_plugins.length > 0) {
      const plugins = format.list(integration.used_by_plugins);
      return (
        <Section
          flexDirection="row"
          justifyContent="end"
          alignItems="center"
          width="auto"
          height="auto"
          gap={0.25}
        >
          <Text
            font="secondary-body"
            color="text-03"
            wordWrap="whitespace-nowrap"
          >
            {t("usedBy", { plugins })}
          </Text>
          <IconTooltip
            tooltip={t("usedByTooltip", { plugins })}
            aria-label={t("usedByTooltip", { plugins })}
          />
        </Section>
      );
    }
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
      {dialog}
    </>
  );
}
