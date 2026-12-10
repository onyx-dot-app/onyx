"use client";

import { useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { Button, Text, type ButtonProps } from "@opal/components";
import { toast } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { SvgKey } from "@opal/icons";
import type { ContainerSizeVariants } from "@opal/types";
import { useSWRConfig } from "swr";
import {
  connectAction,
  connectWithOAuth,
  needsAdmin,
  RedirectRefusedError,
} from "@/lib/integrations/connect";
import { deleteUserConnection, startUserOAuth } from "@/lib/integrations/svc";
import type { MemberIntegration } from "@/lib/integrations/types";
import { isSilentOAuthOutcome, oauthFailureDetail } from "@/lib/oauth/launch";
import { SWR_KEYS } from "@/lib/swr-keys";
import IntegrationCredentialsModal from "@/sections/plugins/IntegrationCredentialsModal";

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
  onBeforeConnect?: () => Promise<void>;
}

/** The sign-in of one integration: OAuth in a new tab, or the API key form.
 * Render `dialog`, and put `focusRef` on the element around the button that
 * calls `connect`; focus returns to its button when the form closes. */
export function useIntegrationConnect(
  integration: MemberIntegration,
  {
    returnPath,
    onConnected,
    onConnectFailed,
    onRedirect,
    onBeforeConnect,
  }: ConnectOptions
) {
  const t = useTranslations("plugins.member.connection");
  const { mutate } = useSWRConfig();
  const [busy, setBusy] = useState(false);
  const [credentialsOpen, setCredentialsOpen] = useState(false);
  const focusRef = useRef<HTMLSpanElement>(null);
  const name = integration.name;

  async function refresh() {
    await mutate(SWR_KEYS.integrations);
  }

  async function connected() {
    toast.success(t("connected", { name }));
    await refresh();
    onConnected?.();
  }

  async function connect() {
    if (integration.auth_method === "api_key") {
      if (onBeforeConnect) {
        setBusy(true);
        try {
          await onBeforeConnect();
        } catch (error) {
          toast.error(error instanceof Error ? error.message : t("failed"));
          return;
        } finally {
          setBusy(false);
        }
      }
      setCredentialsOpen(true);
      return;
    }
    setBusy(true);
    try {
      // The sign-in tab opens inside the click; the work before sign-in runs
      // after it, so a popup blocker does not stop the tab.
      const result = await connectWithOAuth(
        async (path) => {
          await onBeforeConnect?.();
          return startUserOAuth(integration.id, path);
        },
        returnPath,
        onRedirect
      );
      if (result === "connected") await connected();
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
      await onConnectFailed?.();
      await refresh();
    } finally {
      setBusy(false);
    }
  }

  return {
    busy,
    connect: () => void connect(),
    focusRef,
    dialog: credentialsOpen && (
      <IntegrationCredentialsModal
        integration={integration}
        onClose={() => {
          setCredentialsOpen(false);
          setBusy(true);
          void Promise.resolve(onConnectFailed?.()).finally(() => {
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

interface IntegrationConnectButtonProps extends ConnectOptions {
  integration: MemberIntegration;
  allowDisconnect?: boolean;
  /** False: no Connect or Reconnect, and a broken connection offers Disconnect. */
  allowConnect?: boolean;
  /** Size of Connect and Reconnect. Default: "md". */
  size?: ContainerSizeVariants;
  /** Prominence of Connect and Reconnect. Default: "primary" for Reconnect,
   * else "secondary". */
  prominence?: ButtonProps["prominence"];
}

/** Connect, Reconnect, Disconnect or "Ask your admin" for one integration. */
export default function IntegrationConnectButton({
  integration,
  allowDisconnect = false,
  allowConnect = true,
  size = "md",
  prominence,
  ...options
}: IntegrationConnectButtonProps) {
  const t = useTranslations("plugins.member.connection");
  const { mutate } = useSWRConfig();
  const {
    busy: connecting,
    connect,
    focusRef,
    dialog,
  } = useIntegrationConnect(integration, options);
  const [disconnecting, setDisconnecting] = useState(false);
  const busy = connecting || disconnecting;
  const { state } = integration.status;
  const action = allowConnect ? connectAction(integration) : null;
  const askAdmin = !action && allowConnect && needsAdmin(integration);
  const canDisconnect =
    !askAdmin &&
    (state === "connected" || state === "needs_reconnect") &&
    allowDisconnect &&
    integration.auth_mode === "individual";
  const name = integration.name;

  async function disconnect() {
    setDisconnecting(true);
    try {
      await deleteUserConnection(integration.id);
      toast.success(t("disconnected", { name }));
      await mutate(SWR_KEYS.integrations);
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : t("disconnectFailed")
      );
    } finally {
      setDisconnecting(false);
    }
  }

  return (
    <>
      {action ? (
        <span ref={focusRef} className="contents">
          <Button
            key="connect"
            size={size}
            prominence={
              prominence ?? (action === "reconnect" ? "primary" : "secondary")
            }
            icon={busy ? IconLoader : SvgKey}
            disabled={busy}
            aria-label={t(`${action}.ariaLabel`, { name })}
            onClick={(event) => {
              event.stopPropagation();
              connect();
            }}
          >
            {t(`${action}.label`)}
          </Button>
        </span>
      ) : askAdmin ? (
        <Text font="secondary-body" color="text-03">
          {t("askAdmin")}
        </Text>
      ) : null}
      {canDisconnect && (
        <Button
          key="disconnect"
          size="md"
          prominence="secondary"
          disabled={busy}
          aria-label={t("disconnect.ariaLabel", { name })}
          onClick={(event) => {
            event.stopPropagation();
            void disconnect();
          }}
        >
          {t("disconnect.label")}
        </Button>
      )}
      {dialog}
    </>
  );
}
