import { useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import useSWR, { useSWRConfig } from "swr";
import { IconLoader } from "@opal/loaders";
import { Button, CopyButton, Fold, Text } from "@opal/components";
import { Section, toast } from "@opal/layouts";
import {
  SvgChevronDown,
  SvgChevronUp,
  SvgPlay,
  SvgRefreshCw,
  SvgServer,
  SvgStop,
} from "@opal/icons";
import {
  errorHandlingFetcher,
  errorHandlingFetchWith,
  isAuthStatusError,
  isNotFoundError,
} from "@/lib/fetcher";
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
    isValidating,
    mutate: update,
  } = useSWR<LocalServices>(SWR_KEYS.devIntegrations, errorHandlingFetcher, {
    shouldRetryOnError: false,
  });
  const pending = useRef<AbortController | null>(null);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- aborts the pending local-services request on unmount
  useEffect(() => () => pending.current?.abort(), []);
  const [busy, setBusy] = useState(false);
  const [expanded, setExpanded] = useState(false);
  if ((!data && !error) || isAuthStatusError(error) || isNotFoundError(error))
    return null;
  const { running, registered, providers = [] } = data ?? {};
  const canTeardown = running || registered;

  async function toggle() {
    if (pending.current) return;
    const request = new AbortController();
    pending.current = request;
    setBusy(true);
    try {
      const result = await errorHandlingFetchWith<LocalServices>(
        SWR_KEYS.devIntegrations + (canTeardown ? "/teardown" : "/launch"),
        { method: "POST", signal: request.signal }
      );
      if (request.signal.aborted) return;
      // An owner can still tear down services after losing launch access.
      await update(result, { revalidate: canTeardown });
      if (request.signal.aborted) return;
      if (result.running && result.registered) onRegistered();
      setExpanded(false);
      await Promise.all([
        refreshLists(),
        mutate(SWR_KEYS.agentIntegrationCatalog),
      ]);
    } catch {
      if (request.signal.aborted) return;
      toast.error(t("failed"));
      await update().catch(() => undefined);
    } finally {
      pending.current = null;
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
      {error && (
        <>
          <Text as="p" font="secondary-body" color="text-03">
            {t("failed")}
          </Text>
          <Button
            size="sm"
            prominence="secondary"
            icon={isValidating ? IconLoader : SvgRefreshCw}
            disabled={busy || isValidating}
            onClick={() => update()}
          >
            {t("retry")}
          </Button>
        </>
      )}
      {data && (
        <>
          <Text as="p" font="secondary-body" color="text-03">
            {t(running && !registered ? "blocked" : "description")}
          </Text>
          <Button
            key={canTeardown ? "stop" : "start"}
            icon={busy ? IconLoader : canTeardown ? SvgStop : SvgPlay}
            prominence={canTeardown ? "secondary" : "primary"}
            size="md"
            width="full"
            disabled={busy}
            aria-busy={busy}
            onClick={toggle}
          >
            {canTeardown ? t("teardown") : t("launch")}
          </Button>
        </>
      )}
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
