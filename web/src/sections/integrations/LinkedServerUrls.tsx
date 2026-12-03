"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { Button, Card, Text } from "@opal/components";
import { Section, toast } from "@opal/layouts";
import { SvgX } from "@opal/icons";
import { unlinkIntegrationServerUrl } from "@/lib/integrations/svc";
import type { AdminIntegrationDetail } from "@/lib/integrations/types";
import { refreshSkillLists } from "@/lib/skills/cache";
import { SWR_KEYS } from "@/lib/swr-keys";
import { PanelSection } from "@/sections/customize/CustomizePanel";

interface LinkedServerUrlsProps {
  integration: Pick<
    AdminIntegrationDetail,
    "id" | "can_manage" | "extra_server_urls"
  >;
}

export default function LinkedServerUrls({
  integration,
}: LinkedServerUrlsProps) {
  const t = useTranslations("admin.integrations.detail.overview.linkedUrls");
  const { mutate } = useSWRConfig();
  const [busy, setBusy] = useState(false);
  if (integration.extra_server_urls.length === 0) return null;

  async function unlink(url: string) {
    setBusy(true);
    try {
      await unlinkIntegrationServerUrl(integration.id, url);
      await Promise.all([
        mutate(SWR_KEYS.adminIntegration(integration.id)),
        mutate(SWR_KEYS.integrations),
        mutate(SWR_KEYS.adminRequestedIntegrations),
        refreshSkillLists(mutate),
      ]);
    } catch (failure) {
      toast.error(
        failure instanceof Error && failure.message
          ? failure.message
          : t("removeFailed")
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <PanelSection title={t("title")}>
      <Card padding={2} rounding={4} border="solid" color="background-tint-01">
        <Section gap={1} alignItems="stretch" height="auto">
          {integration.extra_server_urls.map((url) => (
            <Section
              key={url}
              flexDirection="row"
              alignItems="center"
              justifyContent="between"
              height="auto"
              gap={2}
            >
              <Text font="secondary-mono" color="text-04" maxLines={1}>
                {url}
              </Text>
              {integration.can_manage && (
                <Button
                  size="sm"
                  prominence="tertiary"
                  icon={SvgX}
                  disabled={busy}
                  aria-label={t("remove", { url })}
                  tooltip={t("remove", { url })}
                  onClick={() => void unlink(url)}
                />
              )}
            </Section>
          ))}
        </Section>
      </Card>
    </PanelSection>
  );
}
