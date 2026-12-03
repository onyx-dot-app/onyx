"use client";

import { useId, useState } from "react";
import { useFormatter, useTranslations } from "next-intl";

import { Button, Collapsible, Text, Tooltip } from "@opal/components";
import { Section } from "@opal/layouts";
import { cn } from "@opal/utils";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import { SvgChevronDown, SvgLoader } from "@opal/icons";
import CometEdge from "@/refresh-components/CometEdge";
import { RunStep } from "@/lib/timeline/components/RunStep";
import { STEP_ICONS } from "@/lib/timeline/icons";
import type { RichStr } from "@opal/types";
import type {
  ApprovalStatus,
  ApprovalSubmitDecision,
} from "@/lib/approvals/types";

export interface ApprovalCardAction {
  id: string;
  name: string;
  description?: string;
}

export interface ApprovalCardProps {
  /** The actions the request covers; the first names a single-action card. */
  actions: ApprovalCardAction[];
  /** Omitted for a single action, the headline is the action name alone. */
  appName?: string;
  /** The request's details, below the action descriptions. */
  body: React.ReactNode;
  /** A second header line that stays visible while the card is collapsed. */
  subtitle?: string | RichStr;
  /**
   * Whether the header opens and closes the details. A card with a short body
   * shows it at all times.
   * @default true
   */
  collapsible?: boolean;
  /** Content at the start of the footer, across from the decisions. */
  footerStart?: React.ReactNode;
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
  status: ApprovalStatus;
  /**
   * Submits a decision. A rejected promise shows an error next to the
   * details; the caller reports a decided request through `status`.
   */
  onDecide: (decision: ApprovalSubmitDecision) => Promise<void>;
}

/**
 * A pending request shows its details and decisions; a decided one, a
 * timeline step whose body holds the details.
 */
export default function ApprovalCard({
  actions: rawActions,
  appName: rawAppName,
  body,
  subtitle,
  approveLabel,
  collapsible = true,
  footerStart,
  expiresAt,
  sessionScope = "session",
  canApproveForSession = true,
  status,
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
    setSubmitting(true);
    setError(false);
    try {
      await onDecide(decision);
    } catch (cause) {
      console.error("Failed to submit approval decision:", cause);
      setError(true);
      // Show the error next to the payload the user tried to decide on.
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
  const scopeCopy = {
    session: {
      decision: "approve_session",
      button: "approveSession",
      record: "approvedForSession",
    },
    chat: {
      decision: "approve_session",
      button: "approveChat",
      record: "approvedForChat",
    },
    command: {
      decision: "approve_command",
      button: "approveCommand",
      record: "approvedForCommand",
    },
  } as const satisfies Record<
    NonNullable<ApprovalCardProps["sessionScope"]>,
    { decision: ApprovalSubmitDecision; button: string; record: string }
  >;
  const scope = scopeCopy[sessionScope];
  const sessionCopy = scope.button;
  // A decided request leaves a one-line record in the timeline.
  const record =
    status === "pending"
      ? null
      : t(`record.${status !== "approvedForSession" ? status : scope.record}`, {
          headline,
        });

  const single = actions.length === 1;

  // The spinner, the headline with its subtitle, and the deadline. A
  // folding header is a button, which holds only inline content.
  const HeadlineBox = collapsible ? "span" : "div";
  const header = (
    <>
      {/* Icons and the deadline center on the headline's first line. */}
      <SvgLoader className="mt-0.5 size-4 shrink-0 stroke-status-info-05 motion-safe:animate-spin" />
      <HeadlineBox className="min-w-0 flex-1">
        {collapsible ? (
          <Text font="main-ui-muted" color="text-04" wordWrap="wrap-anywhere">
            {headline}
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
            {headline}
          </Text>
        )}
        {/* The headline's style in a quieter colour, so the two read as
            one header. */}
        {subtitle &&
          (collapsible ? (
            <span id={subtitleId} className="block leading-none">
              <Text
                font="main-ui-muted"
                color="text-03"
                wordWrap="wrap-anywhere"
              >
                {subtitle}
              </Text>
            </span>
          ) : (
            <Text
              as="p"
              font="main-ui-muted"
              color="text-03"
              wordWrap="wrap-anywhere"
            >
              {subtitle}
            </Text>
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
      {/* A record has no header subtitle, so its details start with it. */}
      {record !== null && subtitle && (
        <Text
          as="p"
          font="secondary-body"
          color="text-03"
          wordWrap="wrap-anywhere"
        >
          {subtitle}
        </Text>
      )}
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
      {/* One live region announces the wait, then the decided record. */}
      <div role="status" className="sr-only">
        <Text as="p" font="main-ui-muted" color="text-04">
          {record !== null ? record : t("header.required", { headline })}
        </Text>
      </div>
      {record !== null ? (
        <RunStep
          status="done"
          icon={STEP_ICONS.request}
          title={record}
          body={details}
        />
      ) : (
        <CometEdge active tone="info" speedSeconds={3.6}>
          <div className="rounded-08 border border-status-info-03 overflow-hidden bg-background-neutral-00">
            {collapsible ? (
              <Collapsible.Root open={isOpen} onOpenChange={setIsOpen}>
                {/* The spinner and the decisions show the wait; only screen
                  readers hear "Approval requested". */}
                <Collapsible.Trigger
                  aria-label={
                    deadlineTime
                      ? t("header.requiredBy", { headline, time: deadlineTime })
                      : t("header.required", { headline })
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
                  {/* Indented under the header text, past the spinner. */}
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
              <Section
                flexDirection="row"
                justifyContent={footerStart ? "between" : "end"}
                gap={1}
                wrap
                height="auto"
              >
                {footerStart}
                {/* The decisions stay at the end, also when the start content
                    wraps above them. */}
                <Section
                  flexDirection="row"
                  justifyContent="end"
                  gap={1}
                  width="fit"
                  height="auto"
                  className="ms-auto"
                >
                  <Button
                    prominence="primary"
                    size="sm"
                    disabled={submitting}
                    onClick={() => void decide("approve_once")}
                    aria-label={
                      approveLabel?.ariaLabel ?? t("approveOnce.ariaLabel")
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
                        prominence="secondary"
                        size="sm"
                        disabled={submitting}
                        onClick={() => void decide(scope.decision)}
                        aria-label={t(`${sessionCopy}.tooltip`)}
                      >
                        {t(`${sessionCopy}.button`)}
                      </Button>
                    </Tooltip>
                  )}
                  <Button
                    prominence="secondary"
                    size="sm"
                    disabled={submitting}
                    onClick={() => void decide("reject")}
                    aria-label={t("reject.ariaLabel")}
                  >
                    {t("reject.button")}
                  </Button>
                </Section>
              </Section>
            </div>
          </div>
        </CometEdge>
      )}
    </div>
  );
}
