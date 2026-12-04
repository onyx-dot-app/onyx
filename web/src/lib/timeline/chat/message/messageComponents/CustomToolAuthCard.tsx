"use client";

import { useEffect } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { useNavigation } from "@opal/navigation";
import { useToolIntegration } from "@/lib/integrations/hooks";
import { integrationHref } from "@/lib/customize/paths";
import { SWR_KEYS } from "@/lib/swr-keys";
import { SvgArrowExchange } from "@opal/icons";
import { Button, MessageCard } from "@opal/components";

interface CustomToolAuthCardProps {
  toolName: string;
  toolId: number | null;
  /** The integration of an app tool, which has no tool ID. */
  integrationId: number | null;
}

/** A tool call that needs the user's sign-in. The card names the call's
 * integration and Connect opens it. It reads the integration statuses again,
 * so the chat's connect prompt shows the connection that failed. */
function CustomToolAuthCard({
  toolName,
  toolId,
  integrationId: appIntegrationId,
}: CustomToolAuthCardProps) {
  const t = useTranslations("chat.messages");
  const navigation = useNavigation();
  const { mutate } = useSWRConfig();
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- revalidates the integrations SWR cache when the auth card mounts, past SWR's dedupe window
  useEffect(() => {
    void mutate(SWR_KEYS.integrations);
  }, [mutate]);
  const { integrationId, integration } = useToolIntegration(
    toolId,
    appIntegrationId
  );
  if (integrationId === null) return null;
  const name = integration?.name ?? toolName;

  return (
    <MessageCard
      outerPadding={1}
      innerPadding={1}
      title={t("customToolAuth.card.title", { toolName: name })}
      description={t("customToolAuth.card.description", { toolName: name })}
      rightChildren={
        <Button
          prominence="primary"
          icon={SvgArrowExchange}
          {...navigation.linkTo(integrationHref(integrationId))}
        >
          {t("customToolAuth.connectButton.label")}
        </Button>
      }
    />
  );
}

export default CustomToolAuthCard;
