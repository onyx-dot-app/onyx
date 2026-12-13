"use client";

import type { ReactNode } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { Button } from "@opal/components";
import type { ToastAction } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { SvgPlus, SvgXCircle } from "@opal/icons";
import { connectStep } from "@/lib/integrations/connect";
import {
  useMemberIntegrations,
  useRefreshIntegration,
} from "@/lib/integrations/hooks";
import { integrationDetailHref } from "@/lib/integrations/utils";
import { SWR_KEYS } from "@/lib/swr-keys";
import {
  useIntegrationConnect,
  useIntegrationDisconnect,
} from "@/sections/plugins/IntegrationConnectButton";

/**
 * The admin's own account on an integration where each user signs in, on
 * the admin page: the same Connect and Disconnect as Customize. `button` is
 * null when the admin has no own sign-in to make. `connectAction` offers
 * Connect in a toast while the admin is not connected.
 */
export function useMyAccountConnection(integrationId: number): {
  button: ReactNode;
  connectAction: ToastAction | undefined;
} {
  const t = useTranslations("admin.integrations.detail.myAccount");
  const { mutate } = useSWRConfig();
  const refreshIntegration = useRefreshIntegration(integrationId);
  const { data } = useMemberIntegrations();
  const integration = data?.find((item) => item.id === integrationId);
  // A connect loads the actions of the account, so the Actions tab reads
  // them again.
  async function refresh() {
    await Promise.all([
      refreshIntegration(),
      mutate(SWR_KEYS.adminIntegrationActions(integrationId)),
    ]);
  }
  const { busy, connect, focusRef, dialog } = useIntegrationConnect(
    integration,
    {
      returnPath: integrationDetailHref(integrationId),
      onConnected: () => void refresh(),
    }
  );
  const { disconnecting, disconnect } = useIntegrationDisconnect(
    integration,
    refresh
  );

  const ownSignIn =
    !!integration &&
    integration.auth_mode === "individual" &&
    (integration.auth_method === "oauth2" ||
      integration.auth_method === "api_key") &&
    integration.access.state !== "not_available";
  if (!integration || !ownSignIn)
    return { button: null, connectAction: undefined };

  if (integration.access.state === "connected") {
    return {
      connectAction: undefined,
      button: integration.access.required ? null : (
        <Button
          variant="danger"
          prominence="secondary"
          icon={disconnecting ? IconLoader : SvgXCircle}
          disabled={disconnecting}
          onClick={disconnect}
        >
          {t("disconnect")}
        </Button>
      ),
    };
  }
  if (connectStep(integration) !== "sign_in")
    return { button: null, connectAction: undefined };
  return {
    connectAction: { icon: SvgPlus, label: t("connect"), onClick: connect },
    button: (
      <>
        <span ref={focusRef} className="contents">
          <Button
            prominence="secondary"
            icon={busy ? IconLoader : SvgPlus}
            disabled={busy}
            onClick={connect}
          >
            {t("connect")}
          </Button>
        </span>
        {dialog}
      </>
    ),
  };
}
