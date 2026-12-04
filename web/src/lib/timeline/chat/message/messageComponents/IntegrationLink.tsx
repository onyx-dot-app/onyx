"use client";

import { useTranslations } from "next-intl";
import { Button } from "@opal/components";
import { SvgPlug } from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import { integrationHref } from "@/lib/customize/paths";

interface IntegrationLinkProps {
  integrationId: number;
  name: string;
}

/** Opens the integration's page from a chat card: what the server offers,
 * its connection and its settings. */
export default function IntegrationLink({
  integrationId,
  name,
}: IntegrationLinkProps) {
  const t = useTranslations("chat.messages.integrationLink");
  const navigation = useNavigation();
  return (
    <Button
      size="sm"
      prominence="tertiary"
      icon={SvgPlug}
      {...navigation.linkTo(integrationHref(integrationId))}
    >
      {t("label", { name })}
    </Button>
  );
}
