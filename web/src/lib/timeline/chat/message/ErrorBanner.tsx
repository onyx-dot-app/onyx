import {
  useEffect,
  useMemo,
  useState,
  type ComponentProps,
  type ReactNode,
} from "react";
import type { IconFunctionComponent } from "@opal/types";
import { SvgChevronDown, SvgChevronRight, SvgRefreshCw } from "@opal/icons";
import {
  Button,
  CopyButton,
  Divider,
  MessageCard,
  Text,
  Hoverable,
} from "@opal/components";
import { Section } from "@opal/layouts";
import { cn } from "@opal/utils";
import {
  getErrorIcon,
  getErrorTitle,
} from "@/lib/timeline/chat/message/errorHelpers";
import {
  PLAYGROUND_LIMIT_POLICY,
  RateLimitDetails,
  RATE_LIMITED_ERROR_CODE,
} from "@/app/app/types";
import { useSalesHandoff } from "@/lib/playground-sales/hooks";
import { salesHandoffParts } from "@/lib/playground-sales/utils";
import SalesActionButton from "@/sections/playground-sales/SalesActionButton";
import MessageFooter from "@/lib/timeline/chat/message/MessageFooter";
import { useTranslations } from "next-intl";
import { useIsSharedChat } from "@/lib/chat/hooks";
import { useCurrentChatState } from "@/app/app/stores/useChatSessionStore";

const COUNTDOWN_TICK_MS = 1_000;

// The countdown as data, so the component owns the translated sentence.
type RateLimitReset =
  | { unit: "now" }
  | { unit: "minutes" | "hours" | "days"; count: number; at: string };

function describeRateLimitReset(
  resetMs: number,
  nowMs: number
): RateLimitReset {
  const remainingMs = resetMs - nowMs;
  if (remainingMs <= 0) return { unit: "now" };

  const minutes = Math.ceil(remainingMs / 60_000);
  const hours = Math.ceil(remainingMs / 3_600_000);
  const days = Math.ceil(remainingMs / 86_400_000);
  const resetDate = new Date(resetMs);
  const at =
    days >= 2
      ? resetDate.toLocaleDateString(undefined, {
          month: "short",
          day: "numeric",
        })
      : resetDate.toLocaleTimeString(undefined, {
          hour: "numeric",
          minute: "2-digit",
        });
  if (minutes < 60) return { unit: "minutes", count: minutes, at };
  if (hours < 48) return { unit: "hours", count: hours, at };
  return { unit: "days", count: days, at };
}

function resolveResetMs(
  resetAt?: string,
  retryAfterSeconds?: number
): number | null {
  if (resetAt) {
    const parsed = Date.parse(resetAt);
    if (!Number.isNaN(parsed)) return parsed;
  }
  if (typeof retryAfterSeconds === "number") {
    return Date.now() + retryAfterSeconds * 1_000;
  }
  return null;
}

/** The countdown to a rate limit's reset, ticking while it shows. */
function useRateLimitResetLine(details: RateLimitDetails): string | null {
  const t = useTranslations("chat.messages");
  const [nowMs, setNowMs] = useState(() => Date.now());
  // A playground limit shows no countdown: its sentence says when it opens
  // again, and the only countdown on the playground is the trial's days left.
  const playground = details.policy === PLAYGROUND_LIMIT_POLICY;
  const resetMs = useMemo(
    () =>
      playground
        ? null
        : resolveResetMs(details.reset_at, details.retry_after_seconds),
    [playground, details.reset_at, details.retry_after_seconds]
  );

  useEffect(() => {
    if (resetMs === null) return;

    setNowMs(Date.now());
    const interval = window.setInterval(
      () => setNowMs(Date.now()),
      COUNTDOWN_TICK_MS
    );
    return () => window.clearInterval(interval);
  }, [resetMs]);

  if (resetMs === null) return null;
  const reset = describeRateLimitReset(resetMs, nowMs);
  switch (reset.unit) {
    case "now":
      return t("rateLimitBanner.tryAgainNow.text");
    case "minutes":
      return t("rateLimitBanner.resetsInMinutes.text", {
        count: reset.count,
        at: reset.at,
      });
    case "hours":
      return t("rateLimitBanner.resetsInHours.text", {
        count: reset.count,
        at: reset.at,
      });
    case "days":
      return t("rateLimitBanner.resetsInDays.text", {
        count: reset.count,
        at: reset.at,
      });
  }
}

/** A secondary line under the error: the model, the tool, a reset time. */
function DetailLine({
  children,
}: {
  children: ComponentProps<typeof Text>["children"];
}) {
  return (
    <Text as="p" font="secondary-body" color="text-03">
      {children}
    </Text>
  );
}

function RateLimitDetailLines({ details }: { details: RateLimitDetails }) {
  const t = useTranslations("chat.messages");
  const resetLine = useRateLimitResetLine(details);
  const playground = details.policy === PLAYGROUND_LIMIT_POLICY;
  const handoff = useSalesHandoff("chat-limit");
  const playgroundLine = salesHandoffParts(
    t("rateLimitBanner.playground.text"),
    handoff
  );
  return (
    <>
      {details.model && !details.shared_model_budget && (
        <DetailLine>{t("rateLimitBanner.otherModels.text")}</DetailLine>
      )}
      {playground && (
        <>
          <DetailLine>{playgroundLine.text}</DetailLine>
          {playgroundLine.action && (
            <Section alignItems="start" height="fit">
              <SalesActionButton action={playgroundLine.action} size="sm" />
            </Section>
          )}
        </>
      )}
      {resetLine && <DetailLine>{resetLine}</DetailLine>}
    </>
  );
}

function StackTrace({ stackTrace }: { stackTrace: string }) {
  const t = useTranslations("chat.messages");
  const [expanded, setExpanded] = useState(false);
  return (
    <Section alignItems="stretch" gap={0.5} height="fit">
      <Section alignItems="start" height="fit">
        <Button
          prominence="tertiary"
          size="sm"
          icon={expanded ? SvgChevronDown : SvgChevronRight}
          onClick={() => setExpanded(!expanded)}
        >
          {t("errorBanner.stackTraceButton.label")}
        </Button>
      </Section>
      {expanded && (
        <div className="max-h-48 overflow-auto whitespace-pre-wrap rounded-08 border border-border-01 bg-background-tint-01 p-3">
          <Text as="p" font="secondary-mono" color="text-03">
            {stackTrace}
          </Text>
        </div>
      )}
    </Section>
  );
}

interface FailedResponseProps {
  icon: IconFunctionComponent;
  title: string;
  error: string;
  /** The model and the tool, when known. */
  details?: ReactNode;
  stackTrace?: string;
  /** Sends the message again; without it there is no Retry. */
  onRetry?: () => void;
}

/**
 * A response that stopped on an error: the error in a card with the error
 * message colors, then the way to try again. The card's icon sits on the step icon rail and its text on the step text rail.
 */
function FailedResponse({
  icon: Icon,
  title,
  error,
  details,
  stackTrace,
  onRetry,
}: FailedResponseProps) {
  const t = useTranslations("chat.messages");
  return (
    <Section gap={1} alignItems="stretch" height="fit">
      <div className="rounded-16 border border-status-error-02 bg-status-error-00 p-[calc(0.25rem-1px)]">
        <Section
          flexDirection="row"
          justifyContent="start"
          alignItems="start"
          gap={2.5}
          padding={2}
          height="fit"
        >
          <Section width={1.25} height={1.25} shrink={false}>
            <Icon aria-hidden size={16} className="stroke-status-error-05" />
          </Section>
          <Section
            justifyContent="start"
            alignItems="stretch"
            gap={0}
            height="fit"
            grow={1}
          >
            <Text as="p" font="main-ui-action" color="text-04">
              {title}
            </Text>
            {error && (
              <Text
                as="p"
                font="secondary-body"
                color="text-03"
                wordWrap="wrap-anywhere"
              >
                {error}
              </Text>
            )}
            {(details || stackTrace) && (
              <>
                <Divider paddingParallel={0} paddingPerpendicular={2} />
                <Section gap={1} alignItems="stretch" height="fit">
                  {details && (
                    <Section gap={0} alignItems="start" height="fit">
                      {details}
                    </Section>
                  )}
                  {stackTrace && <StackTrace stackTrace={stackTrace} />}
                </Section>
              </>
            )}
          </Section>
        </Section>
      </div>
      {onRetry && (
        <Section height="fit" padding={1}>
          <Button icon={SvgRefreshCw} onClick={onRetry}>
            {t("resubmit.regenerateButton.label")}
          </Button>
        </Section>
      )}
    </Section>
  );
}

/** What the server says about an error: the rate limit's fields, and the
 *  model's provider and the tool, when known. */
type ErrorDetails = RateLimitDetails & {
  provider?: string;
  tool_name?: string;
};

interface ErrorBannerProps {
  error: string;
  /** Only this browser's connection failed (`Message.streamLost`): while the
   * chat still follows the response, a status line replaces the error. */
  streamLost?: boolean;
  errorCode?: string;
  isRetryable?: boolean;
  details?: ErrorDetails;
  stackTrace?: string | null;
  resubmit?: () => void;
  /** When the failed response was sent; its toolbar shows it. */
  timeSent?: string;
  /** Show the toolbar at rest, as on the latest message. */
  alwaysShowFooter?: boolean;
  /** True under response text, whose own toolbar comes first. An error with
   * a stack trace still shows its Copy. */
  hideFooter?: boolean;
}

/**
 * A response that failed: an error card with a title for the error's code,
 * the server's message, and below it the model, the tool, a rate limit's
 * reset time and the stack trace, when known. A retryable error that can be
 * sent again offers Retry.
 */
export function ErrorBanner({
  error,
  streamLost = false,
  errorCode,
  isRetryable = true,
  details,
  stackTrace,
  resubmit,
  timeSent,
  alwaysShowFooter = false,
  hideFooter = false,
}: ErrorBannerProps) {
  const t = useTranslations("chat.messages");
  const chatState = useCurrentChatState();
  const title = getErrorTitle(errorCode, {
    RATE_LIMIT: t("errorBanner.rateLimitExceeded.title"),
    RATE_LIMITED: t("errorBanner.usageLimitReached.title"),
    AUTH_ERROR: t("errorBanner.authError.title"),
    PERMISSION_DENIED: t("errorBanner.permissionDenied.title"),
    CONTEXT_TOO_LONG: t("errorBanner.messageTooLong.title"),
    TOOL_CALL_FAILED: t("errorBanner.toolError.title"),
    CONNECTION_ERROR: t("errorBanner.connectionError.title"),
    SERVICE_UNAVAILABLE: t("errorBanner.serviceUnavailable.title"),
    INIT_FAILED: t("errorBanner.initializationError.title"),
    VALIDATION_ERROR: t("errorBanner.validationError.title"),
    BUDGET_EXCEEDED: t("errorBanner.budgetExceeded.title"),
    MODEL_REFUSAL: t("errorBanner.modelRefusal.title"),
    CONTENT_POLICY: t("errorBanner.contentPolicy.title"),
    BAD_REQUEST: t("errorBanner.badRequest.title"),
    NOT_FOUND: t("errorBanner.resourceNotFound.title"),
    API_ERROR: t("errorBanner.apiError.title"),
    RESPONSE_SAVE_ERROR: t("errorBanner.saveError.title"),
    STREAM_GAP: t("errorBanner.streamInterrupted.title"),
    CHAT_STARTUP_ERROR: t("errorBanner.startupError.title"),
    AGENT_EXECUTION_FAILED: t("errorBanner.agentError.title"),
    default: t("errorBanner.genericError.title"),
  });

  const rateLimited = errorCode === RATE_LIMITED_ERROR_CODE;
  const model = details?.model;
  const provider = details?.provider;
  const toolName = details?.tool_name;

  const modelLine = model
    ? provider
      ? t("errorBanner.modelWithProvider.label", { model, provider })
      : t("errorBanner.model.label", { model })
    : null;
  const toolLine = toolName
    ? t("errorBanner.tool.label", { tool: toolName })
    : null;

  const detailLines = rateLimited ? (
    <RateLimitDetailLines details={details ?? {}} />
  ) : (
    <>
      {modelLine && <DetailLine>{modelLine}</DetailLine>}
      {toolLine && <DetailLine>{toolLine}</DetailLine>}
    </>
  );
  const hasDetails = rateLimited || Boolean(model || toolName || stackTrace);

  // Only the owner retries a shared chat's failed answer.
  const shared = useIsSharedChat();
  const canRegenerate =
    isRetryable && Boolean(resubmit) && !rateLimited && !shared;
  // The whole error as text, as a report of it needs: its title, message,
  // model or tool, and stack trace.
  const copyText = [title, error, modelLine, toolLine, stackTrace]
    .filter(Boolean)
    .join("\n\n");
  const description =
    error || (rateLimited ? t("rateLimitBanner.defaultError.text") : "");

  if (streamLost && (chatState === "streaming" || chatState === "cancelling"))
    return (
      <div role="status" className={cn("px-3", hideFooter && "pt-5.5")}>
        <Text as="p" font="main-ui-muted" color="text-03">
          {t("errorBanner.reconnecting.status")}
        </Text>
      </div>
    );

  return (
    <Hoverable.Root group="message">
      {/* The response toolbar above hangs 0.625rem below its message; the
          card keeps 0.75rem from it. */}
      <div className={cn("relative w-full", hideFooter && "pt-5.5")}>
        <div data-testid="chat-error-banner">
          {/* Screen readers hear a new failure once: the card itself has no
              role, and its details hold a countdown that ticks. */}
          <div role="alert" className="sr-only">
            <Text as="p">
              {description ? `${title}. ${description}` : title}
            </Text>
          </div>
          {rateLimited ? (
            <MessageCard
              variant="error"
              outerPadding={1}
              innerPadding={1}
              icon={getErrorIcon(errorCode)}
              title={title}
              description={description}
              bottomChildren={
                hasDetails ? (
                  <Section alignItems="stretch" gap={0.25} height="fit">
                    {detailLines}
                    {stackTrace && !rateLimited && (
                      <StackTrace stackTrace={stackTrace} />
                    )}
                  </Section>
                ) : undefined
              }
            />
          ) : (
            <FailedResponse
              icon={getErrorIcon(errorCode)}
              title={title}
              error={description}
              details={hasDetails ? detailLines : undefined}
              stackTrace={stackTrace ?? undefined}
              onRetry={canRegenerate ? resubmit : undefined}
            />
          )}
        </div>
        {/* Only an error with a stack trace has its own Copy: the trace is
            long, and no other toolbar copies it. */}
        {(!hideFooter || stackTrace) && (
          <MessageFooter timeSent={timeSent} alwaysShow={alwaysShowFooter}>
            {stackTrace && (
              <CopyButton
                prominence="tertiary"
                size="sm"
                getCopyText={() => copyText}
                data-testid="chat-error-banner/copy-button"
              />
            )}
          </MessageFooter>
        )}
      </div>
    </Hoverable.Root>
  );
}
