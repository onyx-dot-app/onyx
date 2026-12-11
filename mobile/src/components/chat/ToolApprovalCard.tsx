// A chat tool call's approval request. RN counterpart of web's ApprovalCard (chat scope): a pending
// request shows its arguments and decisions; a decided one leaves a one-line record.
import { memo, useEffect, useRef, useState } from "react";
import { AccessibilityInfo, Platform, Pressable, View } from "react-native";
import { useQueryClient } from "@tanstack/react-query";
import { stripBidiControls } from "@onyx-ai/shared/utils";

import { postApprovalDecision } from "@/api/chat/approvals";
import { isApiError } from "@/api/errors";
import { ChatStream } from "@/chat/interfaces";
import {
  ApprovalDecision,
  ApprovalStatus,
  decidedStatus,
  ToolApproval,
  useToolApprovalUi,
} from "@/chat/toolApprovals";
import { ApprovalPayload } from "@/components/chat/ApprovalPayload";
import { openUrl } from "@/chat/openSource";
import {
  SCHEDULED_TASK_WORDING,
  ScheduledTaskMeta,
  ScheduledTaskPrompt,
  scheduledTaskApproval,
} from "@/components/chat/ScheduledTaskApproval";
import { Button } from "@/components/ui/button";
import { Icon } from "@/components/ui/icon";
import { Spinner } from "@/components/ui/spinner";
import { Text } from "@/components/ui/text";
import { followUserAnswer } from "@/hooks/followUserAnswer";
import { watchBackgroundAgents } from "@/hooks/useChatSessionController";
import { useReducedMotion } from "@/hooks/useReducedMotion";
import SvgArrowRight from "@/icons/arrow-right";
import SvgCheckSquare from "@/icons/check-square";
import SvgChevronDown from "@/icons/chevron-down";
import SvgClock from "@/icons/clock";
import SvgLoader from "@/icons/loader";
import SvgX from "@/icons/x";
import { useChatSessionStore } from "@/state/chatSessionStore";
import { useSession } from "@/state/session";

const RECORD_PREFIX: Record<Exclude<ApprovalStatus, "pending">, string> = {
  approved: "Approved",
  approvedForSession: "Approved for this chat",
  rejected: "Not approved",
  disabled: "Disabled",
  closed: "No longer waiting",
};

// iOS has no live regions; Android reads `accessibilityLiveRegion` instead.
function announce(message: string): void {
  if (Platform.OS === "ios")
    AccessibilityInfo.announceForAccessibility(message);
}

function ToolApprovalCardComponent({ approval }: { approval: ToolApproval }) {
  const { request, status } = approval;
  const reduceMotion = useReducedMotion();
  const serverUrl = useSession((state) => state.serverUrl);
  const queryClient = useQueryClient();
  const [isOpen, setIsOpen] = useState(true);
  const [recordOpen, setRecordOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState(false);

  // The model, an MCP server or the user can write these strings, so they show without bidi controls.
  const headline = stripBidiControls(request.display_name || request.tool_name);
  // A plugin hook's reason for asking; it stays visible when the card is closed.
  const reason = request.reason ? stripBidiControls(request.reason) : null;
  const task = scheduledTaskApproval(request.tool_name, request.arguments);
  const wording = task ? SCHEDULED_TASK_WORDING[task.kind] : null;
  const header = task
    ? SCHEDULED_TASK_WORDING[task.kind].header
    : `Approval requested: ${headline}`;
  // The create card's prompt names the task; a resume names it here.
  const scheduleLine = task
    ? [
        ...(task.kind === "scheduled_task_resume" ? [task.name] : []),
        task.schedule,
        task.timezone,
      ].join(" · ")
    : null;
  // A subagent's request names its agent, since the response shows it among the root's cards.
  const agentLabel = request.agent_name
    ? `${stripBidiControls(request.agent_name)} wants to run ${headline}`
    : null;
  const commandScope = request.can_approve_for_command === true;
  const prefix =
    status === "approvedForSession" && commandScope
      ? "Approved for this command"
      : status === "pending"
        ? null
        : RECORD_PREFIX[status];
  const record =
    prefix === null ? null : `${prefix}: ${task ? header : headline}`;
  const openTask =
    task?.kind === "scheduled_task_resume" && serverUrl ? (
      <Button
        prominence="tertiary"
        size="sm"
        onPress={() =>
          openUrl(`${serverUrl}/app/scheduled-tasks/${task.task_id}`)
        }
        rightIcon={SvgArrowRight}
        accessibilityHint="Opens the task page in the browser"
        // A 44pt touch target, as tall as the meta parts, so the link lines up with them.
        className="min-h-44 justify-center"
      >
        Open task
      </Button>
    ) : null;

  const message = record ?? header;
  const announced = useRef<string | null>(null);
  useEffect(() => {
    // A loaded history of decided cards stays quiet; a new wait or a change speaks.
    if (announced.current === null && record !== null) {
      announced.current = message;
      return;
    }
    if (announced.current !== message) announce(message);
    announced.current = message;
  }, [message, record]);

  // The decided status shows at once; the resolution packet then confirms it. A background agent's
  // decision has no stream, so status reads reload the session while the agent runs or waits to
  // resume.
  async function decide(decision: ApprovalDecision) {
    const { recordStatus } = useToolApprovalUi.getState();
    // The card's chat; the user can open another one while the decision is in flight.
    const sessionId = useChatSessionStore.getState().currentSessionId;
    setSubmitting(true);
    setError(false);
    let continuation: ChatStream | null = null;
    let gone = false;
    try {
      const response = await postApprovalDecision(
        request.approval_id,
        decision,
      );
      recordStatus(request.approval_id, decidedStatus(response));
      continuation = response.continuation;
    } catch (cause) {
      if (isApiError(cause) && (cause.status === 409 || cause.status === 404)) {
        recordStatus(request.approval_id, "closed");
        gone = true;
      } else {
        console.warn("Could not submit the approval decision", cause);
        setError(true);
        setIsOpen(true);
        announce("Could not submit your decision. Try again.");
      }
    } finally {
      setSubmitting(false);
    }
    // A background agent's later requests and outcomes show only in the saved session.
    followUserAnswer(
      sessionId,
      continuation,
      serverUrl,
      queryClient,
      !gone && request.agent_name
        ? (id) => void watchBackgroundAgents(id, serverUrl, queryClient)
        : undefined,
    );
  }

  if (record !== null) {
    const recordLine = (
      <>
        <Icon
          as={
            status === "approved" || status === "approvedForSession"
              ? SvgCheckSquare
              : status === "rejected" || status === "disabled"
                ? SvgX
                : SvgClock
          }
          size={16}
          className="text-text-04"
        />
        <Text font="main-ui-muted" color="text-04" className="flex-1">
          {record}
        </Text>
      </>
    );
    if (task === null) {
      return (
        <View
          testID="tool-approval-record"
          accessible
          accessibilityLiveRegion="polite"
          accessibilityLabel={record}
          className="flex-row items-center gap-6"
        >
          {recordLine}
        </View>
      );
    }
    return (
      <View testID="tool-approval-record" className="gap-6">
        <Pressable
          onPress={() => setRecordOpen((open) => !open)}
          accessibilityRole="button"
          accessibilityLiveRegion="polite"
          accessibilityLabel={record}
          accessibilityState={{ expanded: recordOpen }}
          className="flex-row items-center gap-6 active:opacity-70"
        >
          {recordLine}
          <View
            style={{ transform: [{ rotate: recordOpen ? "0deg" : "-90deg" }] }}
          >
            <Icon as={SvgChevronDown} size={16} className="text-text-03" />
          </View>
        </Pressable>
        {recordOpen ? (
          <View className="gap-12 pl-[22px]">
            <Text font="main-ui-muted" color="text-03">
              {scheduleLine}
            </Text>
            <ScheduledTaskPrompt prompt={task.prompt} />
            <ScheduledTaskMeta task={task}>{openTask}</ScheduledTaskMeta>
          </View>
        ) : null}
      </View>
    );
  }

  const spinner = reduceMotion ? (
    <Icon as={SvgLoader} size={16} className="text-status-info-05" />
  ) : (
    <Spinner size={16} className="text-status-info-05" />
  );

  const card = (
    <View
      testID="tool-approval-card"
      className="overflow-hidden rounded-08 border border-status-info-02 bg-background-neutral-00"
    >
      {task ? (
        // A scheduled task's card stays open; only its prompt expands.
        <View
          accessible
          accessibilityLiveRegion="polite"
          accessibilityLabel={[header, scheduleLine, reason]
            .filter(Boolean)
            .join(". ")}
          className="flex-row items-center gap-8 px-12 pt-8"
        >
          {spinner}
          {/* One header block: the same type style, with a quieter subtitle. */}
          <View className="flex-1">
            <Text font="main-ui-muted" color="text-04" maxLines={2}>
              {header}
            </Text>
            {/* The schedule wraps, so its time zone always shows. */}
            <Text font="main-ui-muted" color="text-03">
              {scheduleLine}
            </Text>
            {reason ? (
              <Text font="main-ui-muted" color="text-03">
                {reason}
              </Text>
            ) : null}
          </View>
        </View>
      ) : (
        <Pressable
          onPress={() => setIsOpen((open) => !open)}
          accessibilityRole="button"
          accessibilityLiveRegion="polite"
          accessibilityLabel={reason ? `${header}. ${reason}` : header}
          accessibilityState={{ expanded: isOpen }}
          className="flex-row items-center gap-8 px-12 py-8 active:bg-background-tint-02"
        >
          {spinner}
          <View className="flex-1">
            <Text font="main-ui-muted" color="text-04" maxLines={2}>
              {header}
            </Text>
            {reason ? (
              <Text font="main-ui-muted" color="text-03">
                {reason}
              </Text>
            ) : null}
          </View>
          <View style={{ transform: [{ rotate: isOpen ? "0deg" : "-90deg" }] }}>
            <Icon as={SvgChevronDown} size={16} className="text-text-03" />
          </View>
        </Pressable>
      )}
      {task || isOpen ? (
        <View
          className={
            task ? "gap-6 pb-8 pl-36 pr-12 pt-12" : "gap-6 pb-8 pl-36 pr-12"
          }
        >
          {task ? (
            <ScheduledTaskPrompt prompt={task.prompt} />
          ) : (
            <ApprovalPayload payload={request.arguments} />
          )}
          {error ? (
            <Text
              font="secondary-body"
              color="status-error-05"
              accessibilityLiveRegion="assertive"
            >
              Could not submit your decision. Try again.
            </Text>
          ) : null}
        </View>
      ) : null}
      <View
        testID="tool-approval-footer"
        className="flex-row flex-wrap items-center justify-end gap-x-8 gap-y-4 px-12 pb-12 pt-4"
      >
        {task ? (
          // The task's integrations and skills sit left of the buttons; on a narrow card they wrap
          // above them.
          <View className="grow pl-24">
            <ScheduledTaskMeta task={task}>{openTask}</ScheduledTaskMeta>
          </View>
        ) : null}
        <View className="flex-row flex-wrap justify-end gap-4">
          <Button
            prominence="primary"
            size="md"
            disabled={submitting}
            onPress={() => void decide("approve_once")}
            accessibilityLabel={
              wording?.approveLabel ?? "Approve this action once"
            }
          >
            {wording?.approve ?? "Approve once"}
          </Button>
          {commandScope ? (
            <Button
              prominence="secondary"
              size="md"
              disabled={submitting}
              onPress={() => void decide("approve_command")}
              accessibilityLabel="Approve now and run this action without asking again until the command exits"
            >
              Approve for this command
            </Button>
          ) : request.can_approve_for_chat !== false ? (
            <Button
              prominence="secondary"
              size="md"
              disabled={submitting}
              onPress={() => void decide("approve_session")}
              accessibilityLabel="Approve now and run this tool without asking again for the rest of this chat"
            >
              Approve for this chat
            </Button>
          ) : null}
          <Button
            prominence="secondary"
            size="md"
            disabled={submitting}
            onPress={() => void decide("reject")}
            accessibilityLabel="Reject this action"
          >
            Reject
          </Button>
        </View>
      </View>
    </View>
  );
  if (agentLabel === null) return card;
  return (
    <View className="gap-8">
      <Text font="secondary-body" color="text-03">
        {agentLabel}
      </Text>
      {card}
    </View>
  );
}

// Approvals rebuild on every streamed packet; the request and status stay the same until a change.
export const ToolApprovalCard = memo(
  ToolApprovalCardComponent,
  (prev, next) =>
    prev.approval.request === next.approval.request &&
    prev.approval.status === next.approval.status,
);
