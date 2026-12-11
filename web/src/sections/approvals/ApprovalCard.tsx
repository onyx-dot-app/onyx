"use client";

import { useId, useState } from "react";
import { useFormatter, useTranslations } from "next-intl";

import {
  Button,
  Collapsible,
  Text,
  Tooltip,
  CometEdge,
} from "@opal/components";
import { Section } from "@opal/layouts";
import { cn } from "@opal/utils";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import { SvgChevronDown, SvgLoader } from "@opal/icons";
import type { RichStr } from "@opal/types";
import type { ApprovalSubmitDecision } from "@/lib/approvals/types";

export interface ApprovalCardAction {
  id: string;
  name: string;
  description?: string;
}

interface ApprovalCardContentProps {
  /** The actions the request covers; the first names a single-action card. */
  actions: ApprovalCardAction[];
  /** Omitted for a single action, the headline is the action name alone. */
  appName?: string;
  /** The request's details, below the action descriptions. */
  body: React.ReactNode;
  /** Who asks: a background subagent's or a multi-model answer's name.
   *  Defaults to Onyx. */
  requester?: string;
  /** The header's title. Defaults to "{requester} wants to run {headline}". */
  title?: string | RichStr;
  /** What screen readers hear when the card shows, and the folding header's
   *  name. Defaults to "Approval requested: {headline}". */
  announcement?: string;
  /** A second header line that stays visible while the card is collapsed. */
  subtitle?: string | RichStr;
  /**
   * Whether the header opens and closes the details. A card with a short body
   * shows it at all times.
   * @default true
   */
  collapsible?: boolean;
  /** A summary in the footer, above the decisions. */
  footerSummary?: React.ReactNode;
  /** Replaces "Approve once" for an action with its own verb. */
  approveLabel?: { button: string | RichStr; ariaLabel: string };
  /** ISO 8601 deadline shown while the request waits. */
  expiresAt?: string | null;
  /**
   * What "approve for session" covers: a chat, or the rest of
   * a VM command, which submits "approve_command".
   */
  sessionScope?: "session" | "chat" | "command";
  canApproveForSession?: boolean;
}

export type ApprovalCardProps = ApprovalCardContentProps &
  (
    | {
        decisions?: never;
        /**
         * Submits a decision. A rejected promise shows an error next to the
         * details; the caller removes a decided request.
         */
        onDecide: (decision: ApprovalSubmitDecision) => Promise<void>;
      }
    | {
        /** Buttons in place of the approval decisions, for a request the
         *  user answers another way: the dismissal first, the primary last. */
        decisions: React.ReactNode;
        onDecide?: never;
      }
  );

/** A request that waits for a decision: its details and the decisions. */
export default function ApprovalCard({
  actions: rawActions,
  appName: rawAppName,
  body,
  subtitle: rawSubtitle,
  requester: rawRequester,
  title: rawTitle,
  announcement,
  approveLabel,
  collapsible = true,
  footerSummary,
  expiresAt,
  sessionScope = "session",
  canApproveForSession = true,
  decisions,
  onDecide,
}: ApprovalCardProps) {
  const t = useTranslations("common.approvalCard");
  const format = useFormatter();
  const [isOpen, setIsOpen] = useState(true);
  const subtitleId = useId();
  const deadlineTime = expiresAt
    ? format.dateTime(new Date(expiresAt), {
        hour: "numeric",
        minute: "2-digit",
      })
    : null;
  const deadline = deadlineTime ? t("deadline", { time: deadlineTime }) : null;
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState(false);

  async function decide(decision: ApprovalSubmitDecision) {
    if (!onDecide) return;
    setSubmitting(true);
    setError(false);
    try {
      await onDecide(decision);
    } catch (cause) {
      console.error("Failed to submit approval decision:", cause);
      setError(true);
      setIsOpen(true);
    } finally {
      setSubmitting(false);
    }
  }

  // Integrations and tools choose these strings, so they show without bidi
  // controls; PayloadView strips the payload's.
  const actions = rawActions.map((item) => ({
    ...item,
    name: stripBidiControls(item.name),
    description:
      item.description === undefined
        ? undefined
        : stripBidiControls(item.description),
  }));
  const appName =
    rawAppName === undefined ? undefined : stripBidiControls(rawAppName);
  // A plugin hook's reason can be the subtitle.
  const subtitle =
    typeof rawSubtitle === "string"
      ? stripBidiControls(rawSubtitle)
      : rawSubtitle;
  const action = actions[0];
  const headline =
    actions.length === 1 && action
      ? appName
        ? t("headline.singleAction", { action: action.name, app: appName })
        : action.name
      : t("headline.multiAction", {
          count: actions.length,
          app: appName ?? "",
        });
  const required = announcement ?? t("header.required", { headline });
  // Every card names who asks the same way; requesters choose their names.
  const title =
    rawTitle ??
    t("title", {
      requester:
        rawRequester === undefined
          ? t("defaultRequester")
          : stripBidiControls(rawRequester),
      headline,
    });
  const scopeCopy = {
    session: {
      decision: "approve_session",
      button: "approveSession",
    },
    chat: {
      decision: "approve_session",
      button: "approveChat",
    },
    command: {
      decision: "approve_command",
      button: "approveCommand",
    },
  } as const satisfies Record<
    NonNullable<ApprovalCardProps["sessionScope"]>,
    { decision: ApprovalSubmitDecision; button: string }
  >;
  const scope = scopeCopy[sessionScope];
  const sessionCopy = scope.button;
  const single = actions.length === 1;

  // The spinner, the headline with its subtitle, and the deadline. A
  // folding header is a button, which holds only inline content.
  const HeadlineBox = collapsible ? "span" : "div";
  const header = (
    <>
      {/* Icons and the deadline center on the headline's first line. */}
      <SvgLoader className="mt-0.5 size-4 shrink-0 stroke-status-info-05 motion-safe:animate-spin" />
      <HeadlineBox
        data-request-title=""
        tabIndex={-1}
        className="min-w-0 flex-1 outline-none"
      >
        {collapsible ? (
          <Text font="main-ui-muted" color="text-04" wordWrap="wrap-anywhere">
            {title}
          </Text>
        ) : (
          // A card that does not fold keeps its headline to one line; a cut
          // headline shows in full in a tooltip.
          <Text
            as="p"
            font="main-ui-muted"
            color="text-04"
            maxLines={1}
            overflowTooltip
          >
            {title}
          </Text>
        )}
        {subtitle &&
          (collapsible ? (
            <span id={subtitleId} dir="auto" className="block leading-none">
              <Text
                font="main-ui-muted"
                color="text-03"
                wordWrap="wrap-anywhere"
              >
                {subtitle}
              </Text>
            </span>
          ) : (
            <div dir="auto">
              <Text
                as="p"
                font="main-ui-muted"
                color="text-03"
                wordWrap="wrap-anywhere"
              >
                {subtitle}
              </Text>
            </div>
          ))}
      </HeadlineBox>
      {deadline && (
        <span className="mt-0.5">
          <Text
            font="secondary-body"
            color="text-03"
            wordWrap="whitespace-nowrap"
          >
            {deadline}
          </Text>
        </span>
      )}
    </>
  );

  const details = (
    <Section gap={1.5} alignItems="stretch" height="auto">
      {single
        ? action?.description && (
            <Text
              font="secondary-body"
              color="text-03"
              wordWrap="wrap-anywhere"
            >
              {action.description}
            </Text>
          )
        : actions.map((item) => (
            <Text
              key={item.id}
              font="secondary-body"
              color="text-04"
              wordWrap="wrap-anywhere"
            >
              {item.description
                ? t("actionWithDescription", {
                    action: item.name,
                    description: item.description,
                  })
                : item.name}
            </Text>
          ))}
      {body}
      {error && (
        <Text as="p" role="alert" font="secondary-body" color="status-error-05">
          {t("submitError")}
        </Text>
      )}
    </Section>
  );

  return (
    <div>
      <div role="status" className="sr-only">
        <Text as="p" font="main-ui-muted" color="text-04">
          {required}
        </Text>
      </div>
      <CometEdge>
        {/* The comet draws on this box, around the scrolling one. */}
        <div className="rounded-08">
          {/* A long request scrolls inside the card's edge. */}
          <div className="rounded-08 max-h-[45dvh] overflow-y-auto bg-background-neutral-00">
            {collapsible ? (
              <Collapsible.Root open={isOpen} onOpenChange={setIsOpen}>
                <Collapsible.Trigger
                  aria-label={
                    deadlineTime
                      ? t("header.requiredBy", { headline, time: deadlineTime })
                      : required
                  }
                  aria-describedby={subtitle ? subtitleId : undefined}
                  className="flex w-full items-start gap-2 px-3 py-2 text-start transition-colors hover:bg-background-tint-02"
                >
                  {header}
                  <SvgChevronDown
                    className={cn(
                      "mt-0.5 size-4 shrink-0 stroke-text-03 transition-transform duration-150",
                      !isOpen && "-rotate-90"
                    )}
                  />
                </Collapsible.Trigger>
                <Collapsible.Content>
                  <div className="ps-9 pe-3 pb-2">{details}</div>
                </Collapsible.Content>
              </Collapsible.Root>
            ) : (
              <>
                <div className="px-3 pt-2.5 pb-1">
                  <Section
                    flexDirection="row"
                    justifyContent="start"
                    alignItems="start"
                    gap={2}
                    height="auto"
                  >
                    {header}
                  </Section>
                </div>
                <div className="ps-9 pe-3 pt-1 pb-1">{details}</div>
              </>
            )}
            <div className="px-3 pb-3 pt-1">
              <Section gap={1} alignItems="stretch" height="auto">
                {footerSummary}
                <Section
                  flexDirection="row"
                  justifyContent="between"
                  gap={1}
                  wrap
                  height="auto"
                >
                  {onDecide ? (
                    <>
                      <Button
                        prominence="secondary"
                        size="sm"
                        disabled={submitting}
                        onClick={() => void decide("reject")}
                        aria-label={t("reject.ariaLabel")}
                      >
                        {t("reject.button")}
                      </Button>
                      <Section
                        flexDirection="row"
                        justifyContent="end"
                        gap={1}
                        width="fit"
                        height="auto"
                      >
                        <Button
                          prominence={
                            canApproveForSession ? "secondary" : "primary"
                          }
                          size="sm"
                          disabled={submitting}
                          onClick={() => void decide("approve_once")}
                          aria-label={
                            approveLabel?.ariaLabel ??
                            t("approveOnce.ariaLabel")
                          }
                        >
                          {approveLabel?.button ?? t("approveOnce.button")}
                        </Button>
                        {canApproveForSession && (
                          <Tooltip
                            tooltip={t(`${sessionCopy}.tooltip`)}
                            delayDuration={200}
                          >
                            <Button
                              prominence="primary"
                              size="sm"
                              disabled={submitting}
                              onClick={() => void decide(scope.decision)}
                              aria-label={t(`${sessionCopy}.tooltip`)}
                            >
                              {t(`${sessionCopy}.button`)}
                            </Button>
                          </Tooltip>
                        )}
                      </Section>
                    </>
                  ) : (
                    decisions
                  )}
                </Section>
              </Section>
            </div>
          </div>
        </div>
      </CometEdge>
    </div>
  );
}
