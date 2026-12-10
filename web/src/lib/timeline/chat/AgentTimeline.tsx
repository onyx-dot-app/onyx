"use client";

import React, {
  useCallback,
  useContext,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useFormatter, useLocale, useTranslations } from "next-intl";
import { Presence } from "@opal/components";
import { SvgListTree } from "@opal/icons";
import { Section } from "@opal/layouts";
import { prefersReducedMotion } from "@opal/utils";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import { StopReason } from "@/app/app/services/streamingModels";
import { FullChatState } from "@/lib/timeline/chat/message/messageComponents/types";
import {
  TurnGroup,
  TransformedStep,
  groupSpawnSteps,
  runStatus,
} from "@/lib/timeline/chat/transformers";
import { useTimelineHeader } from "@/lib/timeline/chat/hooks/useTimelineHeader";
import { useTimelineStepState } from "@/lib/timeline/chat/hooks/useTimelineStepState";
import { useStreamingStartTime } from "@/app/app/stores/useChatSessionStore";
import { RunCard } from "@/lib/timeline/components/RunCard";
import {
  type RunStepKind,
  runStepKind,
} from "@/lib/timeline/chat/message/messageComponents/renderMessageComponent";
import {
  findRunStepRow,
  RunStepOpenContext,
  type RunStepOpenState,
  useRunStepOpenState,
} from "@/lib/timeline/components/RunStep";
import { TimelineRoot } from "@/lib/timeline/components/primitives/TimelineRoot";
import { ChatStep } from "@/lib/timeline/chat/ChatStep";
import type { TimelineEntryStatus } from "@/lib/timeline/types";
import {
  type AwaitingUser,
  readToolRequests,
  stepRequestState,
  ToolRequestDeciderContext,
} from "@/lib/chat/toolApprovals";
import { useToolRequestStates } from "@/lib/chat/hooks";

/**
 * A run with at most this many steps shows each step as a hoisted run card
 * (one step each); a run with more is one collapsed run card. Change it here.
 */
export const MAX_HOISTED_STEPS = 5;

/** How long the hoisted step cards take to fold into the run card, in ms. */
const HANDOVER_MS = 300;

/** hoisted → handover → collapsed; a run never goes back. */
type RunLayout = "hoisted" | "handover" | "collapsed";

export interface AgentTimelineProps {
  /** Turn groups from usePacketProcessor */
  turnGroups: TurnGroup[];
  /** Chat state for rendering content */
  chatState: FullChatState;
  /** Whether the stop packet has been seen */
  stopPacketSeen?: boolean;
  /** Reason for stopping (if stopped) */
  stopReason?: StopReason;
  /** Whether final answer is coming (affects last connector) */
  finalAnswerComing?: boolean;
  /** Whether there is display content after timeline */
  hasDisplayContent?: boolean;
  /** Processing duration in seconds (for completed messages) */
  processingDurationSeconds?: number;
  /** Tool processing duration from backend (via MESSAGE_START packet) */
  toolProcessingDuration?: number;
  /** A code mode program works between tool calls; it has no step */
  codeModeWorking?: boolean;
  /** A tool call in the latest turn waits for the user's approval or
   * answers */
  awaitingUser?: AwaitingUser | null;
  /** The run is the response's first, so the response's start and duration
   * time it. A later run times itself while it works here. */
  isFirstRun?: boolean;
  /** The open steps of every run of the response, so a step stays open when
   * it moves to another run. A run alone keeps its own. */
  stepOpenState?: RunStepOpenState;
}

/**
 * Custom prop comparison for AgentTimeline memoization.
 * Prevents unnecessary re-renders when parent renders but props haven't meaningfully changed.
 */
function areAgentTimelinePropsEqual(
  prev: AgentTimelineProps,
  next: AgentTimelineProps
): boolean {
  return (
    prev.turnGroups === next.turnGroups &&
    prev.stopPacketSeen === next.stopPacketSeen &&
    prev.stopReason === next.stopReason &&
    prev.finalAnswerComing === next.finalAnswerComing &&
    prev.hasDisplayContent === next.hasDisplayContent &&
    prev.processingDurationSeconds === next.processingDurationSeconds &&
    prev.chatState === next.chatState &&
    prev.toolProcessingDuration === next.toolProcessingDuration &&
    prev.codeModeWorking === next.codeModeWorking &&
    prev.awaitingUser === next.awaitingUser &&
    prev.isFirstRun === next.isFirstRun &&
    prev.stepOpenState === next.stepOpenState
  );
}

interface ChatRunStep {
  id: string;
  status: TimelineEntryStatus;
  step: TransformedStep;
  /** What the step's request waits for, or why its call did not run. */
  note?: string;
  /** The call's name while it waits or after it did not run, from its
   *  request. */
  neutralTitle?: string;
}

/** One run of a chat response's steps, on the shared run card. */
export const AgentTimeline = React.memo(function AgentTimeline({
  turnGroups,
  chatState,
  stopPacketSeen = false,
  stopReason,
  hasDisplayContent = false,
  processingDurationSeconds,
  toolProcessingDuration,
  codeModeWorking = false,
  awaitingUser = null,
  isFirstRun = true,
  stepOpenState: sharedOpenState,
}: AgentTimelineProps) {
  const { headerText, userStopped } = useTimelineHeader(
    turnGroups,
    stopReason,
    codeModeWorking,
    awaitingUser
  );
  const memoryChanges = useTimelineStepState(turnGroups);
  const streamingStartTime = useStreamingStartTime();
  const tRequest = useTranslations("chat.messages.timeline.request");
  const tApproval = useTranslations("common.approvalCard");
  const viewerDecides = useContext(ToolRequestDeciderContext);

  const runSteps = useMemo(
    () => groupSpawnSteps(turnGroups.flatMap((group) => group.steps)),
    [turnGroups]
  );
  const stepRequests = useMemo(
    () => runSteps.map((step) => readToolRequests(step.packets)),
    [runSteps]
  );
  const requests = useMemo(() => stepRequests.flat(), [stepRequests]);
  const requestStates = useToolRequestStates(requests);
  const stepStates = useMemo(
    () =>
      stepRequests.map((entries) => stepRequestState(entries, requestStates)),
    [stepRequests, requestStates]
  );

  // A step whose request waits shows that in place of its running state; a
  // call whose approval did not pass stopped, and says so. Either way the
  // step's title is the call's name, as its request names it.
  const steps: ChatRunStep[] = runSteps.map((step, index) => {
    const status = runStatus(step.packets, stopPacketSeen, userStopped);
    const request = stepStates[index] ?? null;
    if (request === null) return { id: step.key, status, step };
    const asked = stepRequests[index]?.find(
      (entry) => entry.kind === "approval" && entry.agentName === null
    );
    const neutralTitle =
      asked?.kind !== "approval"
        ? undefined
        : asked.request.app_name
          ? tApproval("headline.singleAction", {
              action: stripBidiControls(asked.request.display_name),
              app: stripBidiControls(asked.request.app_name),
            })
          : stripBidiControls(asked.request.display_name);
    if (request.kind === "notRun")
      return {
        id: step.key,
        status: "stopped",
        step,
        note: tRequest(`notRun.${request.reason}`),
        neutralTitle,
      };
    return {
      id: step.key,
      status: "waiting",
      step,
      note: tRequest(
        request.awaits === "approval"
          ? viewerDecides
            ? "waitingForApproval"
            : "waitingForOwnerApproval"
          : viewerDecides
            ? "waitingForAnswer"
            : "waitingForOwnerAnswer"
      ),
      neutralTitle,
    };
  });

  // A request whose call shows no step keeps the run's waiting card.
  const waitShownByStep = steps.some((step) => step.status === "waiting");
  // The run works until the stream ends or text follows it. A wait for an
  // approval or an answer keeps it working after text.
  const isActive =
    !stopPacketSeen && (!hasDisplayContent || awaitingUser !== null);
  // A finished run says what it did by kind, in the order it first did each:
  // "Searched the web, ran 2 commands".
  const tSummary = useTranslations("chat.messages.timeline.runSummary");
  const format = useFormatter();
  const locale = useLocale();
  const doneText = useMemo(() => {
    if (isActive) return undefined;
    const counts = new Map<RunStepKind, number>();
    for (const { step, status } of steps) {
      if (status === "error") continue;
      const kind = runStepKind(step.packets);
      if (kind) counts.set(kind, (counts.get(kind) ?? 0) + 1);
    }
    if (counts.size === 0) return undefined;
    // A run of only knowledge-base queries says so. Among other kinds, the
    // queries count as commands, as they always have.
    if (counts.size > 1 && counts.has("query")) {
      const queries = counts.get("query") ?? 0;
      const commands = counts.get("command") ?? 0;
      const merged = new Map<RunStepKind, number>();
      for (const [kind, count] of counts) {
        if (kind === "query" || kind === "command") {
          if (!merged.has("command")) merged.set("command", queries + commands);
        } else {
          merged.set(kind, count);
        }
      }
      counts.clear();
      for (const [kind, count] of merged) counts.set(kind, count);
    }
    const summary = format.list(
      Array.from(counts, ([kind, count]) => tSummary(kind, { count })),
      { type: "unit", style: "short" }
    );
    const [first = "", ...rest] = summary;
    return first.toLocaleUpperCase(locale) + rest.join("");
  }, [isActive, steps, tSummary, format, locale]);
  // A later run starts when its first step arrives here, which can be well
  // before its run card mounts.
  const [runStartedAt, setRunStartedAt] = useState<number | undefined>(() =>
    isActive && steps.length > 0 ? Date.now() : undefined
  );
  const hasSteps = steps.length > 0;
  useLayoutEffect(() => {
    if (runStartedAt === undefined && isActive && hasSteps) {
      setRunStartedAt(Date.now());
    }
  }, [runStartedAt, isActive, hasSteps]);
  // When the run stopped working here, for a run card that first mounts
  // after that and so never timed the run itself.
  const [runEndedAt, setRunEndedAt] = useState<number | undefined>();
  useLayoutEffect(() => {
    if (runStartedAt !== undefined && !isActive && runEndedAt === undefined) {
      setRunEndedAt(Date.now());
    }
  }, [runStartedAt, isActive, runEndedAt]);
  if (isActive && runEndedAt !== undefined) setRunEndedAt(undefined);
  const localDurationSeconds =
    runStartedAt !== undefined && runEndedAt !== undefined
      ? Math.max(1, Math.round((runEndedAt - runStartedAt) / 1000))
      : undefined;

  const hoisted = steps.length > 0 && steps.length <= MAX_HOISTED_STEPS;
  const [layout, setLayout] = useState<RunLayout>(
    hoisted ? "hoisted" : "collapsed"
  );
  const [cardHandedOver, setCardHandedOver] = useState(false);
  // One set for the step cards and the run card, so an open step stays open
  // across the handover.
  const ownOpenState = useRunStepOpenState();
  const stepOpenState = sharedOpenState ?? ownOpenState;
  // A step was open at the handover: the run card takes over at once and
  // open, so the step the user reads does not vanish.
  const [handedOverOpen, setHandedOverOpen] = useState(false);
  if (hoisted && layout === "collapsed") setLayout("hoisted");
  if (!hoisted && layout === "hoisted") {
    const keepOpen = Array.from(stepOpenState.openIds).some((openId) =>
      steps.some((step) => openId.startsWith(`${step.id}:`))
    );
    setLayout(keepOpen || prefersReducedMotion() ? "collapsed" : "handover");
    setCardHandedOver(true);
    setHandedOverOpen(keepOpen);
  }

  const boxRef = useRef<HTMLDivElement>(null);
  const stepsRef = useRef<HTMLDivElement>(null);
  const cardRef = useRef<HTMLDivElement>(null);
  const focusedStepRef = useRef<string | null | undefined>(undefined);
  const moveFocusToCard = useCallback((card: HTMLElement) => {
    const stepId = focusedStepRef.current;
    if (stepId === undefined) return;
    focusedStepRef.current = undefined;
    const row = stepId === null ? null : findRunStepRow(card, stepId);
    (
      row?.querySelector<HTMLElement>("button") ??
      card.querySelector<HTMLElement>("button")
    )?.focus();
  }, []);
  // A handover with an open step skips the animation; move focus here.
  useLayoutEffect(() => {
    if (layout === "collapsed" && cardRef.current) {
      moveFocusToCard(cardRef.current);
    }
  }, [layout, moveFocusToCard]);
  useLayoutEffect(() => {
    if (layout !== "handover") return;
    const box = boxRef.current;
    const stepList = stepsRef.current;
    const card = cardRef.current;
    if (!box || !stepList || !card) {
      setLayout("collapsed");
      return;
    }
    moveFocusToCard(card);
    // The box closes from the step cards' height to the run card's, while
    // each step card slides up into the first one's place and fades.
    const ease = `${HANDOVER_MS}ms ease-in-out`;
    box.style.height = `${stepList.offsetHeight}px`;
    const items = Array.from(
      stepList.querySelectorAll<HTMLElement>("[data-run-handover-step]")
    );
    const top = items[0]?.offsetTop ?? 0;
    const offsets = items.map((item) => item.offsetTop - top);
    void box.offsetHeight;
    box.style.transition = `height ${ease}`;
    box.style.height = `${card.offsetHeight}px`;
    // Shrink toward the top inline-start corner, so the icons keep their
    // column.
    const origin =
      getComputedStyle(box).direction === "rtl" ? "top right" : "top left";
    items.forEach((item, index) => {
      item.style.transformOrigin = origin;
      item.style.transition = `transform ${ease}, opacity ${ease}`;
      item.style.transform = `translateY(${-(offsets[index] ?? 0)}px) scale(0.96)`;
      item.style.opacity = "0";
    });
    const done = window.setTimeout(() => {
      box.style.height = "";
      box.style.transition = "";
      setLayout("collapsed");
    }, HANDOVER_MS);
    return () => window.clearTimeout(done);
  }, [layout]);

  const stepCards = (
    <RunStepOpenContext.Provider value={stepOpenState}>
      <TimelineRoot>
        <Section alignItems="stretch" gap={2} height="auto">
          {steps.slice(0, MAX_HOISTED_STEPS).map((runStep) => (
            // A step that arrives while the run works rises in; a saved run's
            // steps appear at once.
            <Presence
              key={runStep.id}
              appear={isActive}
              grow
              data-run-handover-step=""
            >
              <ChatStep
                step={runStep.step}
                status={runStep.status}
                position={{ isFirst: true, isLast: true }}
                chatState={chatState}
                stopPacketSeen={stopPacketSeen}
                stopReason={stopReason}
                note={runStep.note}
                neutralTitle={runStep.neutralTitle}
              />
            </Presence>
          ))}
          <Presence show={awaitingUser !== null && !waitShownByStep} grow>
            <RunCard
              steps={[]}
              workingText={headerText}
              isActive
              renderStep={() => null}
            />
          </Presence>
        </Section>
      </TimelineRoot>
    </RunStepOpenContext.Provider>
  );

  return (
    // The step cards and the run card share one box, so the step cards keep
    // their state into the handover and the run card stays mounted after it.
    <div ref={boxRef} className="relative">
      {layout !== "hoisted" && (
        <div key="card" ref={cardRef}>
          <Presence appear={cardHandedOver && !handedOverOpen}>
            <RunCard
              steps={steps}
              workingText={headerText}
              doneText={doneText}
              icon={SvgListTree}
              appear={!cardHandedOver}
              startFolded={cardHandedOver && !handedOverOpen}
              startOpen={handedOverOpen}
              stepOpenState={stepOpenState}
              isActive={isActive}
              autoCollapse={hasDisplayContent}
              streamingStartTime={
                isFirstRun ? streamingStartTime : runStartedAt
              }
              durationSeconds={
                (isFirstRun
                  ? (toolProcessingDuration ?? processingDurationSeconds)
                  : undefined) ?? localDurationSeconds
              }
              summary={{
                memoryChanges,
              }}
              renderStep={(runStep, position) => (
                <ChatStep
                  step={runStep.step}
                  status={runStep.status}
                  position={position}
                  chatState={chatState}
                  stopPacketSeen={stopPacketSeen}
                  stopReason={stopReason}
                  note={runStep.note}
                  neutralTitle={runStep.neutralTitle}
                />
              )}
            />
          </Presence>
        </div>
      )}
      {layout !== "collapsed" && (
        <div
          key="steps"
          ref={stepsRef}
          className={
            layout === "handover"
              ? "absolute inset-x-0 top-0 pointer-events-none"
              : undefined
          }
          aria-hidden={layout === "handover" || undefined}
          inert={layout === "handover" || undefined}
          onFocus={(event) => {
            focusedStepRef.current =
              event.target instanceof Element
                ? (event.target
                    .closest("[data-run-step-id]")
                    ?.getAttribute("data-run-step-id") ?? null)
                : null;
          }}
          onBlur={(event) => {
            if (!event.currentTarget.contains(event.relatedTarget)) {
              focusedStepRef.current = undefined;
            }
          }}
        >
          {stepCards}
        </div>
      )}
    </div>
  );
}, areAgentTimelinePropsEqual);

export default AgentTimeline;
