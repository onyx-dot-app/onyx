"use client";

import { useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { Button, MessageCard, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { usePathname, useSearchParams } from "@opal/navigation";
import { cn } from "@opal/utils";
import type { ConnectTarget } from "@/app/app/services/streamingModels";
import { locationKey } from "@/app/app/services/submitLocation";
import { useNudgedCard, useToolQuestionAnswers } from "@/lib/chat/hooks";
import {
  CONNECT_QUESTION_ID,
  CONNECTED_LABEL,
  NOT_CONNECTED_LABEL,
  type ToolQuestionCall,
} from "@/lib/chat/toolQuestions";
import { fetchErrorDetail } from "@/lib/fetcher";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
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
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const { mutate } = useSWRConfig();
  const card = useNudgedCard(request.question_request_id);
  const sendAnswers = useToolQuestionAnswers(request.question_request_id);
  const { data: integrations } = useMemberIntegrations();
  const integration =
    integrations?.find((item) => item.id === target.integration_id) ?? null;
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // The cached status can be older than the failed sign-in that opened this
  // request, so only a status read after the card showed can continue it.
  const [fresh, setFresh] = useState(false);
  const continued = useRef(false);
  const pending = status.kind === "pending";

  useEffect(() => {
    let shown = true;
    void mutate(SWR_KEYS.integrations).finally(() => shown && setFresh(true));
    return () => {
      shown = false;
    };
  }, [mutate]);

  async function answer(label: string) {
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
    } finally {
      setSubmitting(false);
    }
  }

  const connected = fresh && integration?.status.state === "connected";
  useEffect(() => {
    if (!pending || !connected || continued.current) return;
    continued.current = true;
    void answer(CONNECTED_LABEL);
    // `answer` changes each render, and the flag sends one answer.
  }, [pending, connected]);

  if (!pending) return null;
  const name = integration?.name ?? target.name;
  return (
    <div
      ref={card.ref}
      data-testid="tool-connect-card"
      className={cn(card.shaking && "motion-safe:animate-shake")}
      onAnimationEnd={card.onAnimationEnd}
    >
      <MessageCard
        outerPadding={1}
        innerPadding={1}
        title={t("card.title", { name })}
        description={t("card.description")}
        rightChildren={
          <Section flexDirection="row" gap={2} width="fit" height="auto">
            <Button
              prominence="secondary"
              disabled={submitting}
              onClick={() => void answer(NOT_CONNECTED_LABEL)}
            >
              {t("notNow.label")}
            </Button>
            {integration && (
              <IntegrationConnectButton
                integration={integration}
                returnPath={locationKey(pathname, searchParams.toString())}
              />
            )}
          </Section>
        }
      />
      {error && (
        <Text as="p" role="alert" font="secondary-body" color="status-error-05">
          {error}
        </Text>
      )}
    </div>
  );
}
