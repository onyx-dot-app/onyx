"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Button, MessageCard } from "@opal/components";
import { toast } from "@opal/layouts";
import {
  useMemberIntegrations,
  useRefreshIntegrationLists,
} from "@/lib/integrations/hooks";
import { linkIntegrationServerUrl } from "@/lib/integrations/svc";
import {
  integrationLogo,
  serverBrandLogo,
} from "@/sections/integrations/integrationLogo";

interface UseExistingSuggestionProps {
  serverName: string;
  serverUrl: string;
  /** For an organization request, only an integration the organization can
   * use meets it; a private one would satisfy only its owner. */
  forOrganization: boolean;
  onLinked: () => void;
}

export default function UseExistingSuggestion({
  serverName,
  serverUrl,
  forOrganization,
  onLinked,
}: UseExistingSuggestionProps) {
  const t = useTranslations("admin.integrations.add.useExisting");
  const refreshLists = useRefreshIntegrationLists(true);
  const { data } = useMemberIntegrations();
  const [busy, setBusy] = useState(false);
  const logo = serverBrandLogo(serverName, serverUrl);
  const match = logo
    ? (data ?? []).find(
        (integration) =>
          integration.access.can_manage &&
          integration.access.state !== "turned_off" &&
          integrationLogo(integration) === logo &&
          (!forOrganization ||
            integration.access.shared_with_everyone ||
            integration.access.installation_policy !== "NOT_AVAILABLE")
      )
    : undefined;
  if (!match) return null;

  async function use() {
    if (!match) return;
    setBusy(true);
    try {
      await linkIntegrationServerUrl(match.id, serverUrl);
      await refreshLists();
      toast.success(t("done", { name: match.name }));
      onLinked();
    } catch (failure) {
      toast.error(
        failure instanceof Error && failure.message
          ? failure.message
          : t("failed", { name: match.name })
      );
      setBusy(false);
    }
  }

  return (
    <MessageCard
      variant="info"
      icon={integrationLogo(match)}
      title={t("title", { name: match.name })}
      description={t("description")}
      outerPadding={1}
      innerPadding={1}
      rightChildren={
        <Button
          prominence="secondary"
          disabled={busy}
          onClick={() => void use()}
        >
          {t("action", { name: match.name })}
        </Button>
      }
    />
  );
}
