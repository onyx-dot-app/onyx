"use client";

import { useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { Button, Text } from "@opal/components";
import { cn } from "@opal/utils";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import type { ToolQuestionRequest } from "@/app/app/services/streamingModels";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import {
  clearUnsavedChrome,
  unsavedChrome,
} from "@/lib/chat/browser/chromeChoice";
import { useNudgedCard, useToolQuestionAnswers } from "@/lib/chat/hooks";
import {
  BROWSER_SWITCH_QUESTION_ID,
  NOT_SWITCHED_LABEL,
  SWITCH_LABEL,
} from "@/lib/chat/toolQuestions";
import { fetchErrorDetail } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import ApprovalCard from "@/sections/approvals/ApprovalCard";

interface ToolBrowserSwitchCardProps {
  request: ToolQuestionRequest;
  target: "chrome" | "sandbox";
  requester?: string;
}

export default function ToolBrowserSwitchCard({
  request,
  target,
  requester,
}: ToolBrowserSwitchCardProps) {
  const t = useTranslations("chat.browserSwitch");
  const tCard = useTranslations("common.approvalCard");
  const tQuestion = useTranslations("chat.messages.toolQuestion");
  const { mutate } = useSWRConfig();
  const {
    ref: cardRef,
    shaking,
    onAnimationEnd,
  } = useNudgedCard(request.question_request_id);
  const sendAnswers = useToolQuestionAnswers(request.question_request_id);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const sending = useRef(false);

  async function answer(label: string) {
    if (sending.current) return;
    sending.current = true;
    setSubmitting(true);
    setError(null);
    const sessionId = useChatSessionStore.getState().currentSessionId;
    try {
      await sendAnswers([
        {
          question_id: BROWSER_SWITCH_QUESTION_ID,
          option_labels: [label],
          user_note: null,
        },
      ]);
      if (label === SWITCH_LABEL && sessionId !== null) {
        // The server changed the chat's switch. A choice that the switch lost
        // and that names the other browser would send the chat back with its
        // next message.
        const stale = unsavedChrome(sessionId);
        if (stale !== null && stale !== target) clearUnsavedChrome(sessionId);
        void mutate(SWR_KEYS.chatChromeBrowser(sessionId));
      }
    } catch (cause) {
      console.error("Failed to answer the browser switch card:", cause);
      setError(fetchErrorDetail(cause) ?? tQuestion("submitError"));
    } finally {
      sending.current = false;
      setSubmitting(false);
    }
  }

  const requesterName =
    requester === undefined
      ? tCard("defaultRequester")
      : stripBidiControls(requester);
  const title =
    target === "chrome"
      ? t("chromeTitle", { requester: requesterName })
      : t("sandboxTitle", { requester: requesterName });
  const reason = request.questions[0]?.question;
  return (
    <div
      ref={cardRef}
      data-testid="tool-browser-switch-card"
      className={cn(shaking && "motion-safe:animate-shake")}
      onAnimationEnd={onAnimationEnd}
    >
      <ApprovalCard
        actions={[{ id: target, name: title }]}
        title={title}
        announcement={title}
        subtitle={
          target === "chrome" ? t("chromeDescription") : t("sandboxDescription")
        }
        body={
          reason ? (
            <Text
              as="p"
              dir="auto"
              font="secondary-body"
              color="text-03"
              wordWrap="wrap-anywhere"
            >
              {stripBidiControls(reason)}
            </Text>
          ) : null
        }
        // In the footer, so that a failure shows on a folded card too.
        footerSummary={
          error && (
            <Text
              as="p"
              role="alert"
              font="secondary-body"
              color="status-error-05"
            >
              {error}
            </Text>
          )
        }
        decisions={
          <>
            <Button
              prominence="secondary"
              size="sm"
              disabled={submitting}
              onClick={() => void answer(NOT_SWITCHED_LABEL)}
            >
              {t("notNow")}
            </Button>
            <Button
              prominence="primary"
              size="sm"
              disabled={submitting}
              onClick={() => void answer(SWITCH_LABEL)}
            >
              {t("switchButton")}
            </Button>
          </>
        }
      />
    </div>
  );
}
