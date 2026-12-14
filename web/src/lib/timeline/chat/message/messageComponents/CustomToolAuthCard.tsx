"use client";

import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { useNavigation, usePathname, useSearchParams } from "@opal/navigation";
import { locationKey } from "@/lib/routes";
import { useToolIntegration } from "@/lib/integrations/hooks";
import { withChatAccess } from "@/lib/integrations/chat";
import { integrationHref } from "@/lib/customize/paths";
import { SWR_KEYS } from "@/lib/swr-keys";
import { SvgArrowExchange } from "@opal/icons";
import { Button, MessageCard } from "@opal/components";
import IntegrationConnectButton from "@/sections/plugins/IntegrationConnectButton";

interface CustomToolAuthCardProps {
  toolName: string;
  toolId: number | null;
  /** The integration of an app tool, which has no tool ID. */
  integrationId: number | null;
}

/** A tool call that failed for the user's sign-in. The card names the call's
 * integration and connects it in place, or links to its page when only that
 * page can fix the sign-in. It reads the integration statuses again. */
function CustomToolAuthCard({
  toolName,
  toolId,
  integrationId: appIntegrationId,
}: CustomToolAuthCardProps) {
  const t = useTranslations("chat.messages");
  const navigation = useNavigation();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const { mutate } = useSWRConfig();
  const [connectedHere, setConnectedHere] = useState(false);
  useEffect(() => {
    void mutate(SWR_KEYS.integrations);
  }, [mutate]);
  const { integrationId, integration: listed } = useToolIntegration(
    toolId,
    appIntegrationId
  );
  const integration = listed ? withChatAccess(listed) : null;
  if (integrationId === null || connectedHere) return null;
  const name = integration?.name ?? toolName;

  return (
    <MessageCard
      outerPadding={1}
      innerPadding={1}
      title={t("customToolAuth.card.title", { toolName: name })}
      description={t("customToolAuth.card.description", { toolName: name })}
      rightChildren={
        integration?.access.state === "not_connected" ? (
          <IntegrationConnectButton
            integration={integration}
            returnPath={locationKey(pathname, searchParams.toString())}
            onConnected={() => setConnectedHere(true)}
            // The look of the link to the page, which takes its place.
            size="lg"
            prominence="primary"
          />
        ) : (
          <Button
            prominence="primary"
            icon={SvgArrowExchange}
            {...navigation.linkTo(integrationHref(integrationId))}
          >
            {t("customToolAuth.connectButton.label")}
          </Button>
        )
      }
    />
  );
}

export default CustomToolAuthCard;
