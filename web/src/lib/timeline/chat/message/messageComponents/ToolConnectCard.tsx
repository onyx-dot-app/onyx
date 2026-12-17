"use client";

import {
  type ReactNode,
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import { Button, Text } from "@opal/components";
import { SvgArrowExchange } from "@opal/icons";
import { useNavigation, usePathname, useSearchParams } from "@opal/navigation";
import { cn } from "@opal/utils";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import type {
  ConnectTarget,
  ToolQuestionRequest,
} from "@/app/app/services/streamingModels";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import { dropUnsavedChrome } from "@/lib/chat/browser/chromeChoice";
import { locationKey } from "@/lib/routes";
import { useNudgedCard, useToolQuestionAnswers } from "@/lib/chat/hooks";
import {
  SWITCH_LABEL,
  CONNECTED_LABEL,
  NOT_CONNECTED_LABEL,
} from "@/lib/chat/toolQuestions";
import { integrationHref } from "@/lib/customize/paths";
import { signsInAgain } from "@/lib/integrations/connect";
import { integrationDetailHref } from "@/lib/integrations/utils";
import { errorHandlingFetcher, fetchErrorDetail } from "@/lib/fetcher";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import { withChatAccess } from "@/lib/integrations/chat";
import type { MemberIntegration } from "@/lib/integrations/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import ApprovalCard, {
  type ApprovalCardProps,
} from "@/sections/approvals/ApprovalCard";
import IntegrationConnectButton from "@/sections/plugins/IntegrationConnectButton";

interface ToolConnectCardProps {
  request: ToolQuestionRequest;
  target: ConnectTarget;
  /** Who asks, when not the chat's own agent. Defaults to Onyx. */
  requester?: string;
}

/** Only a sign-in observed while this card is open can answer automatically.
 * If the app was already connected, the user must still choose Connect. */
export default function ToolConnectCard({
  request,
  target,
  requester,
}: ToolConnectCardProps) {
  const t = useTranslations("chat.messages.toolConnect");
  const tAuth = useTranslations("chat.messages.customToolAuth");
  const navigation = useNavigation();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const { mutate } = useSWRConfig();
  const offer = useOffer(request, requester);
  const { submitting, error, answer } = offer;
  const { data: integrations } = useMemberIntegrations();
  const listed = integrations?.find(
    (item) => item.id === target.integration_id
  );
  const integration = listed ? withChatAccess(listed) : null;
  // The cached status can be older than the offer, so only a status read
  // after the card showed counts.
  const [fresh, setFresh] = useState(false);
  const [refreshFailed, setRefreshFailed] = useState(false);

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
    let shown = true;
    void refresh().then((read) => {
      if (!shown) return;
      setFresh(read);
      setRefreshFailed(!read);
    });
    return () => {
      shown = false;
    };
  }, [refresh]);

  // The state in the chat decides: an app that the user cannot use is not
  // connected, even when its sign-in works. Only a sign-in that the card saw
  // answers by itself, so that opening a chat starts no turn; it answers
  // once; after a refusal the user can answer Connect again or Not now.
  const connected =
    fresh && integration !== null && integration.access.state === "connected";
  const [sawNotConnected, setSawNotConnected] = useState(false);
  if (fresh && integration !== null && !connected && !sawNotConnected)
    setSawNotConnected(true);
  const answeredConnected = useRef(false);
  useEffect(() => {
    if (!connected || !sawNotConnected || answeredConnected.current) return;
    answeredConnected.current = true;
    void answer(CONNECTED_LABEL);
  }, [connected, sawNotConnected]);

  // Apps and requesters choose these names.
  const name = stripBidiControls(integration?.name ?? target.name);
  const title = t("offer.title", {
    requester: offer.requester,
    name,
  });
  const failure = refreshFailed && !error ? t("refresh.error") : error;
  // Only an admin can make the integration available, and the user is one
  // who manages it: the card opens its settings.
  const manages =
    integration?.access.state === "not_available" &&
    integration.access.can_manage;
  const scopes = target.scopes ?? [];
  // The user signs in again: for more scopes, or to a sign-in that stopped
  // working. The text and the button say so alike.
  const reconnect =
    scopes.length > 0 ||
    (integration !== null && signsInAgain(integration.access));
  const subtitle = manages
    ? t("offer.manageDescription", { name })
    : target.needs_admin
      ? t("offer.adminDescription", { name })
      : scopes.length > 0
        ? t("offer.scopesDescription", { name, scopes: scopes.join(", ") })
        : reconnect
          ? t("offer.reconnectDescription", { name })
          : t("offer.description", { name });
  return (
    <OfferCard
      offer={offer}
      actions={[{ id: String(target.integration_id), name }]}
      body={null}
      title={title}
      subtitle={subtitle}
      failure={failure}
      testId="tool-connect-card"
    >
      {refreshFailed ? (
        <Button prominence="primary" size="sm" onClick={() => void recheck()}>
          {t("refresh.retry")}
        </Button>
      ) : !fresh ||
        (connected && sawNotConnected && error === null) ? null : connected ? (
        <Button
          prominence="primary"
          size="sm"
          disabled={submitting}
          onClick={() => void answer(CONNECTED_LABEL)}
        >
          {tAuth("connectButton.label")}
        </Button>
      ) : manages ? (
        <Button
          prominence="primary"
          size="sm"
          {...navigation.linkTo(integrationDetailHref(integration.id))}
        >
          {t("offer.manage.label")}
        </Button>
      ) : integration ? (
        // The current state decides, not the card's saved one: an
        // integration an admin gave access to again can need the user's
        // sign-in, and a connection that lacks the requested scopes
        // shows Reconnect. For a sign-in that only an admin makes, it
        // says so.
        <IntegrationConnectButton
          integration={integration}
          // The subtitle already says to ask an admin.
          hideReason={target.needs_admin}
          reconnect={reconnect}
          returnPath={locationKey(pathname, searchParams.toString())}
          size="sm"
          prominence="primary"
        />
      ) : target.needs_admin ? null : (
        // The integration left the user's list, so only its page can
        // say why. The card answers once a status read shows it
        // connected.
        <Button
          prominence="primary"
          size="sm"
          icon={SvgArrowExchange}
          {...navigation.linkTo(integrationHref(target.integration_id))}
        >
          {tAuth("connectButton.label")}
        </Button>
      )}
    </OfferCard>
  );
}

function useOffer(request: ToolQuestionRequest, requester?: string) {
  const tCard = useTranslations("common.approvalCard");
  const tQuestion = useTranslations("chat.messages.toolQuestion");
  const { mutate } = useSWRConfig();
  const sendAnswers = useToolQuestionAnswers(request.question_request_id);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const sending = useRef(false);
  async function answer(label: string) {
    const question = request.questions[0];
    if (!question || sending.current) return;
    sending.current = true;
    setSubmitting(true);
    setError(null);
    try {
      const sessionId = useChatSessionStore.getState().currentSessionId;
      const answered = await sendAnswers([
        {
          question_id: question.id,
          option_labels: [label],
          user_note: null,
        },
      ]);
      const target = question.browser_switch;
      if (answered && sessionId && target && label === SWITCH_LABEL) {
        // A failed preference save must not undo the switch on the next send.
        dropUnsavedChrome(
          sessionId,
          target === "chrome" ? "sandbox" : "chrome"
        );
        void mutate(SWR_KEYS.chatChromeBrowser(sessionId));
      }
    } catch (cause) {
      console.error("Failed to answer the offer:", cause);
      setError(fetchErrorDetail(cause) ?? tQuestion("submitError"));
    } finally {
      sending.current = false;
      setSubmitting(false);
    }
  }

  return {
    request,
    submitting,
    error,
    answer,
    requester: stripBidiControls(requester ?? tCard("defaultRequester")),
  };
}

interface OfferCardProps extends Pick<
  ApprovalCardProps,
  "actions" | "subtitle" | "body"
> {
  offer: ReturnType<typeof useOffer>;
  title: string;
  testId: string;
  failure?: string | null;
  children: ReactNode;
}

function OfferCard({
  offer,
  testId,
  failure = offer.error,
  children,
  ...card
}: OfferCardProps) {
  const t = useTranslations("chat.messages.toolConnect");
  const { request, submitting, answer } = offer;
  const {
    ref: cardRef,
    shaking,
    onAnimationEnd,
  } = useNudgedCard(request.question_request_id);
  return (
    <div
      ref={cardRef}
      data-testid={testId}
      className={cn(shaking && "motion-safe:animate-shake")}
      onAnimationEnd={onAnimationEnd}
    >
      <ApprovalCard
        {...card}
        announcement={card.title}
        // In the footer, so that a failure shows on a folded card too.
        footerSummary={
          failure && (
            <Text
              as="p"
              role="alert"
              font="secondary-body"
              color="status-error-05"
            >
              {failure}
            </Text>
          )
        }
        decisions={
          <>
            <Button
              prominence="secondary"
              size="sm"
              disabled={submitting}
              onClick={() => void answer(NOT_CONNECTED_LABEL)}
            >
              {t("notNow.label")}
            </Button>
            {children}
          </>
        }
      />
    </div>
  );
}

export function ToolBrowserSwitchCard({
  request,
  target,
  requester,
}: Omit<ToolConnectCardProps, "target"> & { target: "chrome" | "sandbox" }) {
  const t = useTranslations("chat.browserSwitch");
  const offer = useOffer(request, requester);
  const title = t(target === "chrome" ? "chromeTitle" : "sandboxTitle", {
    requester: offer.requester,
  });
  const reason = request.questions[0]?.question;
  return (
    <OfferCard
      offer={offer}
      actions={[{ id: target, name: title }]}
      title={title}
      subtitle={t(
        target === "chrome" ? "chromeDescription" : "sandboxDescription"
      )}
      testId="tool-browser-switch-card"
      body={
        reason && (
          <Text
            as="p"
            dir="auto"
            font="secondary-body"
            color="text-03"
            wordWrap="wrap-anywhere"
          >
            {stripBidiControls(reason)}
          </Text>
        )
      }
    >
      <Button
        prominence="primary"
        size="sm"
        disabled={offer.submitting}
        onClick={() => void offer.answer(SWITCH_LABEL)}
      >
        {t("switchButton")}
      </Button>
    </OfferCard>
  );
}
