"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { Button, MessageCard, Text } from "@opal/components";
import { SvgArrowExchange } from "@opal/icons";
import { Section } from "@opal/layouts";
import { useNavigation, usePathname, useSearchParams } from "@opal/navigation";
import { cn } from "@opal/utils";
import type { ConnectTarget } from "@/app/app/services/streamingModels";
import { locationKey } from "@/lib/routes";
import { useNudgedCard, useToolQuestionAnswers } from "@/lib/chat/hooks";
import {
  CONNECT_QUESTION_ID,
  CONNECTED_LABEL,
  NOT_CONNECTED_LABEL,
  type ToolQuestionCall,
} from "@/lib/chat/toolQuestions";
import { integrationHref } from "@/lib/customize/paths";
import { errorHandlingFetcher, fetchErrorDetail } from "@/lib/fetcher";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import type { MemberIntegration } from "@/lib/integrations/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import IntegrationConnectButton from "@/sections/plugins/IntegrationConnectButton";

interface ToolConnectCardProps {
  question: ToolQuestionCall;
  target: ConnectTarget;
}

/** A call that waits for the user to connect an integration. The response
 * continues once the integration shows as connected, from this card or from
 * another tab, or on "Not now". The call's step says how the request ended. */
export default function ToolConnectCard({
  question,
  target,
}: ToolConnectCardProps) {
  const { request, status } = question;
  const t = useTranslations("chat.messages.toolConnect");
  const tQuestion = useTranslations("chat.messages.toolQuestion");
  const tAuth = useTranslations("chat.messages.customToolAuth");
  const navigation = useNavigation();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const { mutate } = useSWRConfig();
  const {
    ref: cardRef,
    shaking,
    onAnimationEnd,
  } = useNudgedCard(request.question_request_id);
  const sendAnswers = useToolQuestionAnswers(request.question_request_id);
  const { data: integrations } = useMemberIntegrations();
  const integration =
    integrations?.find((item) => item.id === target.integration_id) ?? null;
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // The cached status can be older than the failed sign-in that opened this
  // request, so only a status read after the card showed counts.
  const [fresh, setFresh] = useState(false);
  const [refreshFailed, setRefreshFailed] = useState(false);
  const pending = status.kind === "pending";

  const refresh = useCallback(async () => {
    setRefreshFailed(false);
    // SWR gives the cached list when its own read fails, so the card makes
    // the read: a failure then shows as one.
    const read = await mutate(
      SWR_KEYS.integrations,
      () => errorHandlingFetcher<MemberIntegration[]>(SWR_KEYS.integrations),
      { revalidate: false }
    ).catch(() => undefined);
    return Array.isArray(read);
  }, [mutate]);
  const recheck = useCallback(async () => {
    const read = await refresh();
    setFresh(read);
    setRefreshFailed(!read);
  }, [refresh]);
  useEffect(() => {
    if (!pending) return;
    let shown = true;
    void refresh().then((read) => {
      if (!shown) return;
      setFresh(read);
      setRefreshFailed(!read);
    });
    return () => {
      shown = false;
    };
  }, [refresh, pending]);

  const sending = useRef(false);
  const continued = useRef(false);
  async function answer(label: string) {
    if (sending.current) return;
    sending.current = true;
    setSubmitting(true);
    setError(null);
    try {
      await sendAnswers([
        {
          question_id: CONNECT_QUESTION_ID,
          option_labels: [label],
          user_note: null,
        },
      ]);
    } catch (cause) {
      console.error("Failed to continue after connect:", cause);
      setError(fetchErrorDetail(cause) ?? tQuestion("submitError"));
      // The server decides whether the sign-in works. After it refuses
      // Connect, a new status read shows Reconnect for a sign-in that
      // stopped working, and the next sign-in continues the response. The
      // buttons do not wait for that read.
      if (label === CONNECTED_LABEL) {
        continued.current = false;
        void recheck();
      }
    } finally {
      sending.current = false;
      setSubmitting(false);
    }
  }

  // The response continues by itself only after this card saw the integration
  // not connected and then connected. A sign-in that already works when the
  // card shows gets a Continue button, so a call that keeps failing cannot loop.
  // An integration that an admin turned off, or that the user cannot reach,
  // does not work even with a sign-in.
  const usable =
    integration !== null &&
    integration.access.state !== "turned_off" &&
    integration.access.state !== "no_access";
  const state = fresh ? (usable ? integration.status.state : "unusable") : null;
  const connected = state === "connected";
  const [sawNotConnected, setSawNotConnected] = useState(false);
  useEffect(() => {
    if (state !== null && state !== "connected") setSawNotConnected(true);
  }, [state]);
  useEffect(() => {
    if (!pending || !connected || !sawNotConnected || continued.current) return;
    continued.current = true;
    void answer(CONNECTED_LABEL);
  }, [pending, connected, sawNotConnected]);

  if (!pending) return null;
  const name = integration?.name ?? target.name;
  return (
    <div
      ref={cardRef}
      data-testid="tool-connect-card"
      className={cn(shaking && "motion-safe:animate-shake")}
      onAnimationEnd={onAnimationEnd}
    >
      <MessageCard
        outerPadding={1}
        innerPadding={1}
        title={t(target.needs_admin ? "card.adminTitle" : "card.title", {
          name,
        })}
        description={t(
          target.needs_admin ? "card.adminDescription" : "card.description"
        )}
        rightChildren={
          <Section flexDirection="row" gap={2} width="fit" height="auto">
            <Button
              prominence="secondary"
              disabled={submitting}
              onClick={() => void answer(NOT_CONNECTED_LABEL)}
            >
              {t("notNow.label")}
            </Button>
            {refreshFailed ? (
              <Button prominence="primary" onClick={() => void recheck()}>
                {t("refresh.retry")}
              </Button>
            ) : connected ? (
              <Button
                prominence="primary"
                disabled={submitting}
                onClick={() => void answer(CONNECTED_LABEL)}
              >
                {t("continue.label")}
              </Button>
            ) : !fresh ? null : integration ? (
              // The current state decides, not the card's saved one: an
              // integration an admin turned on again can need the user's
              // sign-in. For a sign-in that only an admin makes, it says so.
              usable ? (
                <IntegrationConnectButton
                  integration={integration}
                  returnPath={locationKey(pathname, searchParams.toString())}
                  // The look of Continue and Try again, which take its place.
                  size="lg"
                  prominence="primary"
                />
              ) : null
            ) : target.needs_admin ? null : (
              // The integration left the user's list, so only its page can
              // say why. The response continues when the status shows as
              // connected.
              <Button
                prominence="primary"
                icon={SvgArrowExchange}
                {...navigation.linkTo(integrationHref(target.integration_id))}
              >
                {tAuth("connectButton.label")}
              </Button>
            )}
          </Section>
        }
      />
      {refreshFailed && !error && (
        <Text as="p" role="alert" font="secondary-body" color="status-error-05">
          {t("refresh.error")}
        </Text>
      )}
      {error && (
        <Text as="p" role="alert" font="secondary-body" color="status-error-05">
          {error}
        </Text>
      )}
    </div>
  );
}
