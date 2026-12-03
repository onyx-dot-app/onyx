"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { Button, MessageCard } from "@opal/components";
import { toast } from "@opal/layouts";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import { linkIntegrationServerUrl } from "@/lib/integrations/svc";
import { refreshSkillLists } from "@/lib/skills/cache";
import { SWR_KEYS } from "@/lib/swr-keys";
import {
  integrationLogo,
  serverBrandLogo,
} from "@/sections/integrations/integrationLogo";

interface UseExistingSuggestionProps {
  serverName: string;
  serverUrl: string;
  onLinked: () => void;
}

export default function UseExistingSuggestion({
  serverName,
  serverUrl,
  onLinked,
}: UseExistingSuggestionProps) {
  const t = useTranslations("admin.integrations.add.useExisting");
  const { mutate } = useSWRConfig();
  const { data } = useMemberIntegrations();
  const [busy, setBusy] = useState(false);
  const logo = serverBrandLogo(serverName, serverUrl);
  const match = logo
    ? (data ?? []).find(
        (integration) =>
          integration.access.can_manage && integrationLogo(integration) === logo
      )
    : undefined;
  if (!match) return null;

  async function use() {
    if (!match) return;
    setBusy(true);
    try {
      await linkIntegrationServerUrl(match.id, serverUrl);
      await Promise.all([
        mutate(SWR_KEYS.integrations),
        mutate(SWR_KEYS.adminRequestedIntegrations),
        refreshSkillLists(mutate),
      ]);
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
