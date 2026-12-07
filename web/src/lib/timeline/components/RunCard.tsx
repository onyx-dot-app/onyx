"use client";

import React, {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import type { IconFunctionComponent, RichStr } from "@opal/types";
import { Line, Presence, Text } from "@opal/components";
import { SvgSparkle } from "@opal/icons";
import { formatDurationSeconds } from "@opal/time";
import { cn } from "@opal/utils";
import { useTranslations } from "next-intl";
import { useStreamingDuration } from "@/lib/timeline/useStreamingDuration";
import { Section } from "@opal/layouts";
import { TimelineRoot } from "@/lib/timeline/components/primitives/TimelineRoot";
import { MemoryTagWithTooltip } from "@/lib/timeline/components/headers/MemoryTagWithTooltip";
import { useRevealOnOpen } from "@/lib/chatScroll/hooks";
import {
  findRunStepRow,
  RunStepOpenContext,
  type RunStepOpenState,
  useRunStepOpenState,
} from "@/lib/timeline/components/RunStep";
import type {
  TimelineEntryStatus,
  TimelineStepPosition,
} from "@/lib/timeline/types";

export interface RunCardStep {
  id: string;
  status: TimelineEntryStatus;
}

/** What the finished card adds on its right side: a memory change. */
export interface RunCardSummary {
  memoryText?: string | null;
  memoryOperation?: "add" | "update" | null;
  memoryId?: number | null;
  memoryIndex?: number | null;
}

export interface RunCardProps<S extends RunCardStep> {
  /** The run's steps, in arrival order. */
  steps: S[];
  renderStep: (step: S, position: TimelineStepPosition) => React.ReactNode;
  /** Header text while the run works. */
  workingText: string;
  /** Header text once the run is done. Defaults to how long it worked. */
  doneText?: string | RichStr;
  /**
   * Whether the run still works. Defaults to a step that streams; a run can
   * also work between steps, such as while it waits for an approval.
   */
  isActive?: boolean;
  /** Fold the run closed once text follows it. */
  autoCollapse?: boolean;
  /** When the run started, for the live timer. Defaults to its first render. */
  streamingStartTime?: number;
  /** The server's duration, shown for a run that did not work here. */
  durationSeconds?: number;
  /** The header's icon while the run works and once it is done. */
  icon?: IconFunctionComponent;
  /**
   * Play the card's entry when it mounts while its run works. Off for a card
   * that takes the place of a run's own step cards (see AgentTimeline).
   */
  appear?: boolean;
  /** Mount folded, even while the run works. */
  startFolded?: boolean;
  /**
   * Mount open, as the user's choice: it starts open even when the run
   * settled, and the fold under text leaves it open.
   */
  startOpen?: boolean;
  summary?: RunCardSummary;
  /** The run's open step ids, when the run also shows its steps elsewhere
   * (AgentTimeline's hoisted step cards). Defaults to the card's own. */
  stepOpenState?: RunStepOpenState;
}

/** The open card's step list scrolls inside this height. */
export const RUN_STEP_LIST_MAX_HEIGHT_CLASS = "max-h-[min(18rem,50dvh)]";

function distanceFromEnd(element: HTMLElement): number {
  return element.scrollHeight - element.clientHeight - element.scrollTop;
}

/**
 * Scrolls the step list as its content grows. While the run works and the
 * user is at the end, the list stays at the end. Otherwise it keeps the step
 * the user last opened in view. A scroll up stops both.
 */
function useStepListScroll(isRunning: boolean) {
  const [list, setList] = useState<HTMLDivElement | null>(null);
  const runningRef = useRef(isRunning);
  useEffect(() => {
    runningRef.current = isRunning;
  }, [isRunning]);
  const atEndRef = useRef(true);
  const lastTopRef = useRef(0);
  const revealIdRef = useRef<string | null>(null);

  useEffect(() => {
    if (!list) return;
    lastTopRef.current = list.scrollTop;
    const content = list.firstElementChild;
    if (!content) return;
    const observer = new ResizeObserver(() => {
      if (runningRef.current && atEndRef.current) {
        list.scrollTop = list.scrollHeight;
        lastTopRef.current = list.scrollTop;
        return;
      }
      const row =
        revealIdRef.current === null
          ? null
          : findRunStepRow(list, revealIdRef.current);
      if (!row) return;
      const rowBox = row.getBoundingClientRect();
      const listBox = list.getBoundingClientRect();
      const delta = Math.min(
        rowBox.bottom - listBox.bottom,
        rowBox.top - listBox.top
      );
      if (delta > 0) {
        list.scrollTop += delta;
        lastTopRef.current = list.scrollTop;
      }
    });
    observer.observe(content);
    return () => observer.disconnect();
  }, [list]);

  const onScroll = useCallback(() => {
    if (!list) return;
    if (distanceFromEnd(list) <= 1) {
      atEndRef.current = true;
    } else if (list.scrollTop < lastTopRef.current) {
      atEndRef.current = false;
      revealIdRef.current = null;
    }
    lastTopRef.current = list.scrollTop;
  }, [list]);

  const reveal = useCallback(
    (id: string | null) => {
      revealIdRef.current = id;
      if (id !== null) atEndRef.current = false;
      else if (list && distanceFromEnd(list) <= 1) atEndRef.current = true;
    },
    [list]
  );

  return { listRef: setList, onScroll, reveal };
}

/**
 * One run of steps as a card: the run header
 * across the top (working or finished), and the steps below it on the rail.
 * A stopped run reads as finished: the answer already says it stopped. Every run folds; it is open while it works and folds once text
 * follows it.
 */
export function RunCard<S extends RunCardStep>({
  steps,
  renderStep,
  workingText,
  doneText,
  isActive,
  autoCollapse = false,
  streamingStartTime,
  durationSeconds,
  icon = SvgSparkle,
  appear = true,
  startFolded = false,
  startOpen = false,
  summary,
  stepOpenState: sharedOpenState,
}: RunCardProps<S>) {
  const t = useTranslations("chat.messages.timeline");
  const isRunning =
    isActive ?? steps.some((step) => step.status === "streaming");
  const [isOpen, setIsOpen] = useState(
    startOpen || (isRunning && !startFolded)
  );
  const [arrivedLive] = useState(appear && isRunning);
  const [initialStepIds] = useState(
    () => new Set(steps.map((step) => step.id))
  );
  const { listRef, onScroll, reveal } = useStepListScroll(isRunning);
  const { rowRef, onToggle } = useRevealOnOpen();
  const ownOpenState = useRunStepOpenState();
  const { openIds, setOpen } = sharedOpenState ?? ownOpenState;
  const stepOpenState = useMemo<RunStepOpenState>(
    () => ({
      openIds,
      contained: true,
      setOpen: (id, open) => {
        reveal(open ? id : null);
        onToggle(open);
        setOpen(id, open);
      },
    }),
    [openIds, setOpen, reveal, onToggle]
  );
  const [initialOpenId] = useState(() => Array.from(openIds).at(-1));
  useEffect(() => {
    if (initialOpenId !== undefined) reveal(initialOpenId);
  }, [initialOpenId, reveal]);
  const userToggled = useRef(startOpen);
  const toggle = () => {
    userToggled.current = true;
    onToggle(!isOpen);
    setIsOpen(!isOpen);
  };

  const didAutoCollapse = useRef(false);
  useEffect(() => {
    if (autoCollapse && !didAutoCollapse.current) {
      didAutoCollapse.current = true;
      if (!userToggled.current) setIsOpen(false);
    }
  }, [autoCollapse]);

  const wasRunning = useRef(isRunning);
  useEffect(() => {
    if (isRunning && !wasRunning.current && !userToggled.current) {
      setIsOpen(true);
    }
    wasRunning.current = isRunning;
  }, [isRunning]);

  // A run that works here is timed in the browser; a saved run shows the
  // server's duration.
  const [startedAt, setStartedAt] = useState<number | undefined>(() =>
    isRunning ? (streamingStartTime ?? Date.now()) : undefined
  );
  useEffect(() => {
    if (isRunning && startedAt === undefined) {
      setStartedAt(streamingStartTime ?? Date.now());
    }
  }, [isRunning, startedAt, streamingStartTime]);
  const elapsedSeconds = useStreamingDuration(isRunning, startedAt);
  const finishedSeconds =
    startedAt !== undefined ? Math.max(1, elapsedSeconds) : durationSeconds;

  const visible = steps.length > 0 || isRunning;
  const foldable = steps.length > 0;

  const duration = finishedSeconds
    ? formatDurationSeconds(finishedSeconds)
    : null;
  const headerTitle = isRunning
    ? workingText
    : (doneText ??
      (duration
        ? t("thoughtDuration.label", { duration })
        : t("thoughtUnknownDuration.label")));

  return (
    <Presence show={visible} appear={arrivedLive} grow>
      <TimelineRoot ref={rowRef}>
        <Line
          filled={isOpen}
          onClick={foldable ? toggle : undefined}
          rightChildren={
            foldable && (
              <>
                {summary?.memoryOperation && (
                  <Presence show={!isRunning && !isOpen} from="end" width="fit">
                    <MemoryTagWithTooltip
                      memoryText={summary.memoryText ?? null}
                      memoryOperation={summary.memoryOperation}
                      memoryId={summary.memoryId ?? null}
                      memoryIndex={summary.memoryIndex ?? null}
                    />
                  </Presence>
                )}
                <Presence
                  show={
                    isRunning
                      ? isOpen && elapsedSeconds > 0
                      : doneText !== undefined && duration !== null
                  }
                  from="end"
                  width="fit"
                >
                  <div className="px-(--padding-text-4)">
                    <Text
                      as="p"
                      font="secondary-body"
                      color="text-03"
                      wordWrap="whitespace-nowrap"
                    >
                      {isRunning
                        ? formatDurationSeconds(elapsedSeconds)
                        : (duration ?? "")}
                    </Text>
                  </div>
                </Presence>
                <div className="px-(--padding-text-4)">
                  <Text
                    as="p"
                    font="secondary-body"
                    color="text-03"
                    wordWrap="whitespace-nowrap"
                  >
                    {t("stepsButton.label", { count: steps.length })}
                  </Text>
                </div>
              </>
            )
          }
          expandable
          expanded={isOpen}
          expandedContent={
            <div
              ref={listRef}
              onScroll={onScroll}
              className={cn(RUN_STEP_LIST_MAX_HEIGHT_CLASS, "overflow-y-auto")}
            >
              <RunStepOpenContext.Provider value={stepOpenState}>
                <Section alignItems="stretch" gap={1} height="auto">
                  {steps.map((step, index) => (
                    <Presence
                      key={step.id}
                      appear={isRunning && !initialStepIds.has(step.id)}
                      grow
                    >
                      {renderStep(step, {
                        isFirst: index === 0,
                        isLast: index === steps.length - 1,
                      })}
                    </Presence>
                  ))}
                </Section>
              </RunStepOpenContext.Provider>
            </div>
          }
          icon={icon}
          title={headerTitle}
          titleKey={isRunning ? "working" : "done"}
          shimmer={isRunning}
        />
      </TimelineRoot>
    </Presence>
  );
}

export default RunCard;
