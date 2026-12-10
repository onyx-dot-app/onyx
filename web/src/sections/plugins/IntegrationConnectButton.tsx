"use client";

import { useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { Button, Text, type ButtonProps } from "@opal/components";
import { toast } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { SvgPlus, SvgSettings, SvgXCircle } from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import type { ContainerSizeVariants } from "@opal/types";
import { useSWRConfig } from "swr";
import { setUpMcpAppHref } from "@/lib/customize/paths";
import {
  connectWithOAuth,
  needsUserSignIn,
  RedirectRefusedError,
} from "@/lib/integrations/connect";
import {
  addMcpApp,
  deleteUserConnection,
  setIntegrationEnabled,
  startUserOAuth,
} from "@/lib/integrations/svc";
import type { McpApp, MemberIntegration } from "@/lib/integrations/types";
import { integrationDetailHref } from "@/lib/integrations/utils";
import { isSilentOAuthOutcome, oauthFailureDetail } from "@/lib/oauth/launch";
import { SWR_KEYS } from "@/lib/swr-keys";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";
import IntegrationCredentialsModal from "@/sections/plugins/IntegrationCredentialsModal";

/** An app of the catalog that the user does not have yet. */
export type ConnectableApp = Pick<
  McpApp,
  "key" | "name" | "access" | "can_set_up"
>;

/** What Connect acts on: an integration, or an app of the catalog that
 * Connect adds for the user first. */
type ConnectTarget =
  | { integration: MemberIntegration; app?: never }
  | { app: ConnectableApp; integration?: never };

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
 * else it turns the integration on. An app of the catalog is added for the
 * user first; when its sign-in does not finish, it stays added and not
 * connected. Render `dialog`, and put `focusRef` on the element around the
 * button that calls `connect`; focus returns to it when the form closes. */
export function useIntegrationConnect(
  target: ConnectTarget,
  { returnPath, onConnected, onConnectFailed, onRedirect }: ConnectOptions
) {
  const t = useTranslations("plugins.member.connection");
  const { mutate } = useSWRConfig();
  const [busy, setBusy] = useState(false);
  const [credentialsOpen, setCredentialsOpen] = useState(false);
  const focusRef = useRef<HTMLSpanElement>(null);
  const { integration, app } = target;
  const name = integration?.name ?? app?.name ?? "";

  async function refresh() {
    await Promise.all([
      mutate(SWR_KEYS.integrations),
      mutate(SWR_KEYS.mcpApps),
    ]);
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
    setBusy(true);
    try {
      if (integration && !needsUserSignIn(integration)) {
        await setIntegrationEnabled(integration.id, true);
        await connected();
      } else if (integration?.auth_method === "api_key") {
        setCredentialsOpen(true);
      } else {
        // The sign-in tab opens inside the click; the work before sign-in
        // runs after it, so a popup blocker does not stop the tab.
        const result = await connectWithOAuth(
          async (path) =>
            startUserOAuth(
              integration?.id ?? (await addMcpApp(app?.key ?? "")).id,
              path
            ),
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
  const [busy, setBusy] = useState(false);
  async function disconnect() {
    if (!integration) return;
    setBusy(true);
    try {
      await deleteUserConnection(integration.id);
      toast.success(t("disconnected", { name: integration.name }));
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : t("disconnectFailed")
      );
    } finally {
      await mutate(SWR_KEYS.integrations);
      setBusy(false);
    }
  }
  return { busy, disconnect: () => void disconnect() };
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
    /** Prominence of Connect. Default: "secondary". */
    prominence?: ButtonProps["prominence"];
    /** Connect and Disconnect as icons with the label in a tooltip, as the
     * install and remove actions of the Skills and Plugins cards. */
    iconOnly?: boolean;
  };

/** The one member control of an integration or an app on every surface,
 * from its member state: Connect when it is not connected; Disconnect when
 * it is connected and not Required; else the reason line, or Set up for a
 * user who can set it up where a member would ask an admin. */
export default function IntegrationConnectButton({
  allowDisconnect = false,
  hideReason = false,
  size = "md",
  prominence = "secondary",
  iconOnly = false,
  ...props
}: IntegrationConnectButtonProps) {
  const t = useTranslations("plugins.member.connection");
  const setUpCopy = useTranslations("admin.integrations.mcpApps");
  const stateCopy = useIntegrationStateCopy();
  const navigation = useNavigation();
  const { returnPath, onConnected, onConnectFailed, onRedirect } = props;
  const target: ConnectTarget = props.integration
    ? { integration: props.integration }
    : { app: props.app };
  const { busy, connect, focusRef, dialog } = useIntegrationConnect(target, {
    returnPath,
    onConnected,
    onConnectFailed,
    onRedirect,
  });
  const { integration } = props;
  const disconnect = useIntegrationDisconnect(integration);
  const access = props.integration
    ? props.integration.access
    : props.app.access;
  const name = props.integration ? props.integration.name : props.app.name;
  const canSetUp = props.integration
    ? props.integration.access.can_manage
    : props.app.can_set_up;
  const setUpHref = props.integration
    ? integrationDetailHref(props.integration.id, "configuration")
    : setUpMcpAppHref(props.app.key);

  if (access.state === "not_available") {
    if (canSetUp && stateCopy.needsSetup(access))
      return (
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
    return hideReason ? null : (
      <Text font="secondary-body" color="text-03">
        {stateCopy.memberReason(access) ?? ""}
      </Text>
    );
  }
  if (access.state === "connected")
    return integration && allowDisconnect && !integration.access.required ? (
      <Button
        size={size}
        variant="danger"
        prominence={iconOnly ? "tertiary" : "secondary"}
        icon={disconnect.busy ? IconLoader : SvgXCircle}
        disabled={disconnect.busy}
        aria-label={t("disconnect.ariaLabel", { name })}
        tooltip={iconOnly ? t("disconnect.ariaLabel", { name }) : undefined}
        onClick={(event) => {
          event.stopPropagation();
          disconnect.disconnect();
        }}
      >
        {iconOnly ? undefined : t("disconnect.label")}
      </Button>
    ) : null;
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
