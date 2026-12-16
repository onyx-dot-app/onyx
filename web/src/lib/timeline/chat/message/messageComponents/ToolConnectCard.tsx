"use client";

import { useCallback, useEffect, useRef, useState } from "react";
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
import { locationKey } from "@/lib/routes";
import { useNudgedCard, useToolQuestionAnswers } from "@/lib/chat/hooks";
import {
  CONNECT_QUESTION_ID,
  CONNECTED_LABEL,
  NOT_CONNECTED_LABEL,
} from "@/lib/chat/toolQuestions";
import { integrationHref, setUpCatalogEntryHref } from "@/lib/customize/paths";
import { signsInAgain } from "@/lib/integrations/connect";
import { integrationDetailHref } from "@/lib/integrations/utils";
import { errorHandlingFetcher, fetchErrorDetail } from "@/lib/fetcher";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import { withChatAccess } from "@/lib/integrations/chat";
import type { MemberIntegration } from "@/lib/integrations/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import ApprovalCard from "@/sections/approvals/ApprovalCard";
import IntegrationConnectButton from "@/sections/plugins/IntegrationConnectButton";

interface ToolConnectCardProps {
  request: ToolQuestionRequest;
  target: ConnectTarget;
  /** Who asks, when not the chat's own agent. Defaults to Onyx. */
  requester?: string;
}

/** The dock's card of an app that the agent offers the user to connect, on
 * the shared approval card. The offer does not pause the response. Once the
 * card sees the sign-in (a status read shows the app not connected, then
 * connected), it answers Connect: the chat then uses the app, and the agent
 * learns of it. An app that is connected already gets a Connect button that
 * answers at once. "Not now" answers that the user did not connect it.
 * Either answer takes the card out of the dock. */
export default function ToolConnectCard({
  request,
  target,
  requester,
}: ToolConnectCardProps) {
  const t = useTranslations("chat.messages.toolConnect");
  const tCard = useTranslations("common.approvalCard");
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
  const listed =
    target.integration_id === null
      ? undefined
      : integrations?.find((item) => item.id === target.integration_id);
  const integration = listed ? withChatAccess(listed) : null;
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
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

  const sending = useRef(false);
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
      console.error("Failed to answer the connect card:", cause);
      setError(fetchErrorDetail(cause) ?? tQuestion("submitError"));
    } finally {
      sending.current = false;
      setSubmitting(false);
    }
  }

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
    requester:
      requester === undefined
        ? tCard("defaultRequester")
        : stripBidiControls(requester),
    name,
  });
  const failure = refreshFailed && !error ? t("refresh.error") : error;
  // Only an admin can make the integration available, and the user is one
  // who manages it: the card opens its settings.
  const manages =
    integration?.access.state === "not_available" &&
    integration.access.can_manage;
  const catalogKey = target.catalog_key ?? null;
  const scopes = target.scopes ?? [];
  // The user signs in again: for more scopes, or to a sign-in that stopped
  // working. The text and the button say so alike.
  const reconnect =
    scopes.length > 0 ||
    (integration !== null && signsInAgain(integration.access));
  const subtitle =
    catalogKey !== null
      ? t("offer.setUpDescription", { name })
      : manages
        ? t("offer.manageDescription", { name })
        : target.needs_admin
          ? t("offer.adminDescription", { name })
          : scopes.length > 0
            ? t("offer.scopesDescription", { name, scopes: scopes.join(", ") })
            : reconnect
              ? t("offer.reconnectDescription", { name })
              : t("offer.description", { name });
  return (
    <div
      ref={cardRef}
      data-testid="tool-connect-card"
      className={cn(shaking && "motion-safe:animate-shake")}
      onAnimationEnd={onAnimationEnd}
    >
      <ApprovalCard
        actions={[
          {
            id: catalogKey ?? String(target.integration_id),
            name,
          },
        ]}
        title={title}
        announcement={title}
        subtitle={subtitle}
        body={null}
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
            {catalogKey !== null ? (
              <Button
                prominence="primary"
                size="sm"
                {...navigation.linkTo(setUpCatalogEntryHref(catalogKey))}
              >
                {t("offer.setUp.label")}
              </Button>
            ) : refreshFailed ? (
              <Button
                prominence="primary"
                size="sm"
                onClick={() => void recheck()}
              >
                {t("refresh.retry")}
              </Button>
            ) : !fresh ||
              (connected &&
                sawNotConnected &&
                error === null) ? null : connected ? (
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
            ) : target.needs_admin || target.integration_id === null ? null : (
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
          </>
        }
      />
    </div>
  );
}
