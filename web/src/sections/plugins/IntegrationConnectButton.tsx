"use client";

import { useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { Button, Text } from "@opal/components";
import { toast } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { SvgKey } from "@opal/icons";
import { useSWRConfig } from "swr";
import {
  connectAction,
  connectWithOAuth,
  needsAdmin,
} from "@/lib/integrations/connect";
import { deleteUserConnection, startUserOAuth } from "@/lib/integrations/svc";
import type { MemberIntegration } from "@/lib/integrations/types";
import { isSilentOAuthOutcome, oauthFailureDetail } from "@/lib/oauth/launch";
import { SWR_KEYS } from "@/lib/swr-keys";
import IntegrationCredentialsModal from "@/sections/plugins/IntegrationCredentialsModal";

interface IntegrationConnectButtonProps {
  integration: MemberIntegration;
  /** Where the OAuth callback returns when no waiting tab closes it. */
  returnPath: string;
  allowDisconnect?: boolean;
  /** False: no Connect or Reconnect, and a broken connection offers Disconnect. */
  allowConnect?: boolean;
  onConnected?: () => void;
  /** Called when a connect attempt fails or is abandoned. The button stays
   * busy until a returned promise settles. */
  onConnectFailed?: () => void | Promise<void>;
  /** Called before a blocked popup moves the sign-in to this tab. */
  onRedirect?: () => void;
  label?: { text: string; ariaLabel: string };
  onBeforeConnect?: () => Promise<void>;
  /** The server refused the saved personal sign-in, which the saved state
   * does not show: offer Reconnect. */
  reconnect?: boolean;
}

function isPersonal(integration: MemberIntegration): boolean {
  return (
    integration.auth_mode === "individual" &&
    (integration.auth_method === "oauth2" ||
      integration.auth_method === "api_key")
  );
}

/** Connect, Reconnect, Disconnect or "Ask your admin" for one integration. */
export default function IntegrationConnectButton({
  integration,
  returnPath,
  allowDisconnect = false,
  allowConnect = true,
  onConnected,
  onConnectFailed,
  onRedirect,
  label,
  onBeforeConnect,
  reconnect = false,
}: IntegrationConnectButtonProps) {
  const t = useTranslations("plugins.member.connection");
  const { mutate } = useSWRConfig();
  const [busy, setBusy] = useState(false);
  const [credentialsOpen, setCredentialsOpen] = useState(false);
  const connectRef = useRef<HTMLSpanElement>(null);
  const { state } = integration.status;
  const action = allowConnect
    ? reconnect &&
      connectAction(integration) === null &&
      isPersonal(integration)
      ? "reconnect"
      : connectAction(integration)
    : null;
  const askAdmin = !action && allowConnect && needsAdmin(integration);
  // A broken connection offers Disconnect beside Reconnect.
  const canDisconnect =
    !askAdmin &&
    (state === "connected" || state === "needs_reconnect") &&
    allowDisconnect &&
    integration.auth_mode === "individual";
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
      if (!isSilentOAuthOutcome(error))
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

  async function disconnect() {
    setBusy(true);
    try {
      await deleteUserConnection(integration.id);
      toast.success(t("disconnected", { name }));
      await refresh();
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : t("disconnectFailed")
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      {action ? (
        <span ref={connectRef} className="contents">
          <Button
            key="connect"
            // As the Install button of a page it has the page buttons' size.
            size={label ? undefined : "md"}
            prominence={
              label || action === "reconnect" ? "primary" : "secondary"
            }
            icon={busy ? IconLoader : label ? undefined : SvgKey}
            disabled={busy}
            aria-label={label?.ariaLabel ?? t(`${action}.ariaLabel`, { name })}
            onClick={(event) => {
              event.stopPropagation();
              void connect();
            }}
          >
            {label?.text ?? t(`${action}.label`)}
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
      {credentialsOpen && (
        <IntegrationCredentialsModal
          integration={integration}
          onClose={() => {
            setCredentialsOpen(false);
            setBusy(true);
            // Focus returns once the button is enabled again.
            void Promise.resolve(onConnectFailed?.()).finally(() => {
              setBusy(false);
              window.requestAnimationFrame(() =>
                connectRef.current?.querySelector("button")?.focus()
              );
            });
          }}
          onConnected={() => {
            setCredentialsOpen(false);
            void connected();
          }}
        />
      )}
    </>
  );
}
