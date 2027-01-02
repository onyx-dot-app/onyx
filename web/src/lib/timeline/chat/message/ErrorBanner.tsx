import {
  useEffect,
  useMemo,
  useState,
  type ComponentProps,
  type ReactNode,
} from "react";
import type { IconFunctionComponent } from "@opal/types";
import { SvgChevronDown, SvgChevronRight, SvgRefreshCw } from "@opal/icons";
import { Button, CopyButton, Divider, Text, Hoverable } from "@opal/components";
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

interface StackTraceProps {
  stackTrace: string;
  /** The whole error as text. The trace is long, and no toolbar copies it. */
  copyText: string;
}

function StackTrace({ stackTrace, copyText }: StackTraceProps) {
  const t = useTranslations("chat.messages");
  const [expanded, setExpanded] = useState(false);
  return (
    <Section alignItems="stretch" gap={0.5} height="fit">
      <Section
        flexDirection="row"
        justifyContent="start"
        alignItems="center"
        gap={0.5}
        height="fit"
      >
        <Button
          prominence="tertiary"
          size="sm"
          icon={expanded ? SvgChevronDown : SvgChevronRight}
          onClick={() => setExpanded(!expanded)}
        >
          {t("errorBanner.stackTraceButton.label")}
        </Button>
        <CopyButton
          prominence="tertiary"
          size="sm"
          getCopyText={() => copyText}
          data-testid="chat-error-banner/copy-button"
        />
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

const NOTICE_COLORS = {
  error: {
    card: "border-status-error-02 bg-status-error-00",
    icon: "stroke-status-error-05",
  },
  warning: {
    card: "border-status-warning-02 bg-status-warning-00",
    icon: "stroke-status-warning-05",
  },
} as const;

interface NoticeCardProps {
  variant: keyof typeof NOTICE_COLORS;
  icon: IconFunctionComponent;
  title: string;
  error?: string;
  /** The model and the tool, when known. */
  details?: ReactNode;
  stackTrace?: string;
  /** The whole error as text, for the stack trace's Copy. */
  copyText?: string;
}

/**
 * A card at the end of a response that did not end as an answer: an error, a
 * time limit, an approval that expired. Its icon sits on the step icon rail,
 * which is also the rail of the toolbar's first icon under it, and its text
 * on the step text rail.
 */
export function NoticeCard({
  variant,
  icon: Icon,
  title,
  error,
  details,
  stackTrace,
  copyText,
}: NoticeCardProps) {
  return (
    <div
      className={cn(
        "rounded-16 border p-[calc(0.25rem-1px)]",
        NOTICE_COLORS[variant].card
      )}
    >
      <Section
        flexDirection="row"
        justifyContent="start"
        alignItems="start"
        gap={2.5}
        padding={2}
        height="fit"
      >
        <Section width={1.25} height={1.25} shrink={false}>
          <Icon aria-hidden size={16} className={NOTICE_COLORS[variant].icon} />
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
                {stackTrace && (
                  <StackTrace
                    stackTrace={stackTrace}
                    copyText={copyText ?? stackTrace}
                  />
                )}
              </Section>
            </>
          )}
        </Section>
      </Section>
    </div>
  );
}

/** What the server says about an error: the rate limit's fields, and the
 *  model's provider and the tool, when known. */
type ErrorDetails = RateLimitDetails & {
  provider?: string;
  tool_name?: string;
};

export interface ErrorCardProps {
  error: string;
  errorCode?: string;
  details?: ErrorDetails;
  stackTrace?: string | null;
}

/**
 * The card of a response that failed: a title for the error's code, the
 * server's message, and below it the model, the tool, a rate limit's reset
 * time and the stack trace, when known. It has no toolbar: under response
 * text the response's toolbar follows it, and `ErrorBanner` adds one where
 * there is no text.
 */
export function ErrorCard({
  error,
  errorCode,
  details,
  stackTrace,
}: ErrorCardProps) {
  const t = useTranslations("chat.messages");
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
  // The whole error as text, as a report of it needs: its title, message,
  // model or tool, and stack trace.
  const copyText = [title, error, modelLine, toolLine, stackTrace]
    .filter(Boolean)
    .join("\n\n");
  const description =
    error || (rateLimited ? t("rateLimitBanner.defaultError.text") : "");

  return (
    <div data-testid="chat-error-banner">
      {/* Screen readers hear a new failure once: the card itself has no
          role, and its details hold a countdown that ticks. */}
      <div role="alert" className="sr-only">
        <Text as="p">{description ? `${title}. ${description}` : title}</Text>
      </div>
      <NoticeCard
        variant="error"
        icon={getErrorIcon(errorCode)}
        title={title}
        error={description}
        details={hasDetails ? detailLines : undefined}
        stackTrace={rateLimited ? undefined : (stackTrace ?? undefined)}
        copyText={copyText}
      />
    </div>
  );
}

interface ErrorBannerProps extends ErrorCardProps {
  isRetryable?: boolean;
  resubmit?: () => void;
  /** When the failed response was sent; its toolbar shows it. */
  timeSent?: string;
  /** Show the toolbar at rest, as on the latest message. */
  alwaysShowFooter?: boolean;
}

/**
 * A response that failed before it showed any text: the error card, then the
 * toolbar, as after every response. A retryable error that can be sent again
 * has Regenerate there.
 */
export function ErrorBanner({
  isRetryable = true,
  resubmit,
  timeSent,
  alwaysShowFooter = false,
  ...card
}: ErrorBannerProps) {
  const t = useTranslations("chat.messages");
  // Only the owner sends a shared chat's failed message again. A usage limit
  // fails again until it resets.
  const shared = useIsSharedChat();
  const canRegenerate =
    isRetryable &&
    Boolean(resubmit) &&
    card.errorCode !== RATE_LIMITED_ERROR_CODE &&
    !shared;

  return (
    <Hoverable.Root group="message">
      <div className="relative w-full">
        <ErrorCard {...card} />
        <MessageFooter timeSent={timeSent} alwaysShow={alwaysShowFooter}>
          {canRegenerate && (
            <Button
              prominence="tertiary"
              icon={SvgRefreshCw}
              size="md"
              tooltip={t("toolbar.regenerateButton.tooltip")}
              aria-label={t("toolbar.regenerateButton.tooltip")}
              onClick={resubmit}
              data-testid="chat-error-banner/regenerate"
            />
          )}
        </MessageFooter>
      </div>
    </Hoverable.Root>
  );
}
