"use client";

import React, {
  useCallback,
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
import { type Packet, StopReason } from "@/app/app/services/streamingModels";
import { constructCurrentMemoryState } from "@/lib/timeline/chat/renderers/memory/memoryStateUtils";
import { isMemoryToolPackets } from "@/lib/timeline/chat/packetHelpers";
import { MemoryTagWithTooltip } from "@/lib/timeline/components/headers/MemoryTagWithTooltip";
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
import type { AwaitingUser } from "@/lib/chat/toolApprovals";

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
}

/** A memory step's tag, from the step's own packets. */
function memoryStepTag(packets: Packet[]): React.ReactNode {
  if (!isMemoryToolPackets(packets)) return undefined;
  const memory = constructCurrentMemoryState(packets);
  if (memory.operation === null) return undefined;
  return (
    <MemoryTagWithTooltip
      memoryText={memory.memoryText}
      memoryOperation={memory.operation}
      memoryId={memory.memoryId}
      memoryIndex={memory.index}
    />
  );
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
  const { memoryText, memoryOperation, memoryId, memoryIndex } =
    useTimelineStepState(turnGroups);
  const streamingStartTime = useStreamingStartTime();

  const steps: ChatRunStep[] = groupSpawnSteps(
    turnGroups.flatMap((group) => group.steps)
  ).map((step) => ({
    id: step.key,
    status: runStatus(step.packets, stopPacketSeen, userStopped),
    step,
  }));
  const isActive =
    !stopPacketSeen && (!hasDisplayContent || awaitingUser !== null);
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
    const summary = format.list(
      Array.from(counts, ([kind, count]) => tSummary(kind, { count })),
      { type: "unit", style: "short" }
    );
    const [first = "", ...rest] = summary;
    return first.toLocaleUpperCase(locale) + rest.join("");
  }, [isActive, steps, tSummary, format, locale]);
  const [runStartedAt, setRunStartedAt] = useState<number | undefined>(() =>
    isActive && steps.length > 0 ? Date.now() : undefined
  );
  const hasSteps = steps.length > 0;
  useLayoutEffect(() => {
    if (runStartedAt === undefined && isActive && hasSteps) {
      setRunStartedAt(Date.now());
    }
  }, [runStartedAt, isActive, hasSteps]);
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
  const ownOpenState = useRunStepOpenState();
  const stepOpenState = sharedOpenState ?? ownOpenState;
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
                headerAccessory={
                  runStep.status === "done"
                    ? memoryStepTag(runStep.step.packets)
                    : undefined
                }
              />
            </Presence>
          ))}
          <Presence show={awaitingUser !== null} grow>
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
                memoryText,
                memoryOperation,
                memoryId,
                memoryIndex,
              }}
              renderStep={(runStep, position) => (
                <ChatStep
                  step={runStep.step}
                  status={runStep.status}
                  position={position}
                  chatState={chatState}
                  stopPacketSeen={stopPacketSeen}
                  stopReason={stopReason}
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
