import { useState } from "react";
import { useTranslations } from "next-intl";
import useSWR, { useSWRConfig } from "swr";
import { IconLoader } from "@opal/loaders";
import { Button, CopyButton, Fold, Text } from "@opal/components";
import { Section, toast } from "@opal/layouts";
import {
  SvgChevronDown,
  SvgChevronUp,
  SvgPlay,
  SvgServer,
  SvgStop,
} from "@opal/icons";
import { errorHandlingFetcher, errorHandlingFetchWith } from "@/lib/fetcher";
import type { LocalServices } from "@onyx-ai/shared/api";
import { useRefreshIntegrationLists } from "@/lib/integrations/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";

const protocols = {
  mcp_server: "MCP",
  graphql: "GraphQL",
  openapi: "OpenAPI",
};

interface LocalIntegrationsProps {
  onRegistered: () => void;
}

export function LocalIntegrations({ onRegistered }: LocalIntegrationsProps) {
  const t = useTranslations("devMode.local");
  const { mutate } = useSWRConfig();
  const refreshLists = useRefreshIntegrationLists();
  const {
    data,
    error,
    mutate: update,
  } = useSWR<LocalServices>(SWR_KEYS.devIntegrations, errorHandlingFetcher, {
    shouldRetryOnError: false,
  });
  const [busy, setBusy] = useState(false);
  const [expanded, setExpanded] = useState(false);
  if (!data || error) return null;
  const { running, registered, providers = [] } = data;

  async function toggle() {
    if (busy) return;
    setBusy(true);
    try {
      const result = await errorHandlingFetchWith<LocalServices>(
        SWR_KEYS.devIntegrations + (running ? "/teardown" : "/launch"),
        { method: "POST" }
      );
      await update(result, { revalidate: false });
      if (result.running && result.registered) onRegistered();
      setExpanded(false);
      await Promise.all([
        refreshLists(),
        mutate(SWR_KEYS.agentIntegrationCatalog),
      ]);
    } catch {
      toast.error(t("failed"));
      await update().catch(() => undefined);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Section
      height="fit"
      alignItems="stretch"
      gap={2}
      padding={2}
      className="rounded-12 bg-background-tint-01"
    >
      <Section height="fit" flexDirection="row" justifyContent="start" gap={2}>
        <SvgServer className="size-4 stroke-theme-primary-05" />
        <Text font="main-ui-action">{t("title")}</Text>
      </Section>
      <Text as="p" font="secondary-body" color="text-03">
        {t(running && !registered ? "blocked" : "description")}
      </Text>
      <Button
        key={running ? "stop" : "start"}
        icon={busy ? IconLoader : running ? SvgStop : SvgPlay}
        prominence={running ? "secondary" : "primary"}
        size="md"
        width="full"
        disabled={busy}
        aria-busy={busy}
        onClick={toggle}
      >
        {running ? t("teardown") : t("launch")}
      </Button>
      {running && providers.length > 0 && (
        <>
          <Button
            size="sm"
            width="full"
            prominence="tertiary"
            rightIcon={expanded ? SvgChevronUp : SvgChevronDown}
            aria-expanded={expanded}
            onClick={() => setExpanded(!expanded)}
          >
            {t("endpoints", { count: providers.length })}
          </Button>
          <Fold open={expanded}>
            <Section
              height="fit"
              gap={2}
              justifyContent="start"
              className="max-h-48 overflow-y-auto"
            >
              {providers.map(({ name, url, shape }) => (
                <Section key={url} height="fit" flexDirection="row" gap={2}>
                  <Section
                    height="fit"
                    alignItems="start"
                    gap={0}
                    className="min-w-0"
                  >
                    <Text font="main-ui-action" maxLines={1} overflowTooltip>
                      {name}
                    </Text>
                    <Text
                      font="secondary-body"
                      color="text-03"
                      maxLines={1}
                      tooltip={url}
                    >
                      {url}
                    </Text>
                  </Section>
                  <Text font="secondary-body" color="text-03">
                    {protocols[shape]}
                  </Text>
                  <CopyButton
                    size="sm"
                    aria-label={t("copy", { name })}
                    tooltip={t("copy", { name })}
                    getCopyText={() => url}
                  />
                </Section>
              ))}
            </Section>
          </Fold>
        </>
      )}
    </Section>
  );
}
