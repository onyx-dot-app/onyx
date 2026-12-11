"use client";

import React, {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import type { IconFunctionComponent, RichStr } from "@opal/types";
import { FOLD_OPEN_MS, Line, Presence, Text } from "@opal/components";
import { SvgSparkle } from "@opal/icons";
import { formatDurationSeconds } from "@opal/time";
import { cn, prefersReducedMotion } from "@opal/utils";
import { useTranslations } from "next-intl";
import { useStreamingDuration } from "@/lib/timeline/useStreamingDuration";
import { Section } from "@opal/layouts";
import { TimelineRoot } from "@/lib/timeline/components/primitives/TimelineRoot";
import { MemoryTagWithTooltip } from "@/lib/timeline/components/headers/MemoryTagWithTooltip";
import type { MemoryChange } from "@/lib/timeline/chat/renderers/memory/memoryStateUtils";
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
  memoryChanges?: MemoryChange[];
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

/** The share of the hidden part that the list scrolls each frame while a
 *  step that opens eases into view. */
const EASE_SHARE = 0.18;
/** The softer share for a step that closes, so the list settles back slowly. */
const CLOSE_EASE_SHARE = 0.1;
/** The ease stops after this long, in case the step never comes into view. */
const EASE_MAX_MS = 1500;

/** How far the list must scroll to bring `row` into view: the part hidden
 *  below, or less, so a row taller than the list keeps its top at the top. */
function revealDelta(list: HTMLElement, row: HTMLElement): number {
  const rowBox = row.getBoundingClientRect();
  const listBox = list.getBoundingClientRect();
  return Math.min(rowBox.bottom - listBox.bottom, rowBox.top - listBox.top);
}

/**
 * Scrolls the step list as its content grows. While the run works and the
 * user is at the end, the list stays at the end. Otherwise it keeps the step
 * the user last opened in view. A scroll up stops both.
 *
 * A step that opens eases into view while its fold opens: each frame the
 * list scrolls a share of what is still hidden, so it moves in one smooth
 * motion with the growing step and settles once the step is in view
 * (`easeIntoView`). Snapping to the hidden part each frame, or scrolling
 * once after the fold, jumped.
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
  // The ease of a step that opens: a frame, or, under reduced motion, the
  // timer that waits for its fold.
  const frameRef = useRef<number | null>(null);
  const spacerRef = useRef<HTMLDivElement>(null);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const cancelPending = useCallback(() => {
    if (spacerRef.current) spacerRef.current.style.height = "0px";
    if (frameRef.current !== null) cancelAnimationFrame(frameRef.current);
    if (timerRef.current !== null) clearTimeout(timerRef.current);
    frameRef.current = null;
    timerRef.current = null;
  }, []);
  useEffect(() => cancelPending, [cancelPending]);

  useEffect(() => {
    if (!list) return;
    lastTopRef.current = list.scrollTop;
    const content = list.firstElementChild;
    if (!content) return;
    const observer = new ResizeObserver(() => {
      if (runningRef.current && atEndRef.current) {
        list.scrollTop = list.scrollHeight;
        // Recorded now, so a user scroll before the scroll event still reads
        // as a scroll up.
        lastTopRef.current = list.scrollTop;
        return;
      }
      // A step that is opening eases into view on its own.
      if (frameRef.current !== null || timerRef.current !== null) return;
      const row =
        revealIdRef.current === null
          ? null
          : findRunStepRow(list, revealIdRef.current);
      if (!row) return;
      const delta = revealDelta(list, row);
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
    // Only a scroll up leaves the end: a growing step can leave the list
    // short of its end between two follow scrolls.
    // A row that closes at the end clamps the scroll down; that is no
    // scroll up, so the end is checked first.
    if (distanceFromEnd(list) <= 1) {
      atEndRef.current = true;
    } else if (list.scrollTop < lastTopRef.current) {
      atEndRef.current = false;
      revealIdRef.current = null;
    }
    lastTopRef.current = list.scrollTop;
  }, [list]);

  // While a step closes, the list eases to where it ends up: the step's
  // header at the top if it was above it, or the list's end. The spacer after
  // the steps makes up for the height the fold loses, so the browser does not
  // clamp the scroll at the fold's pace (a tall last step); it shrinks with
  // the ease.
  const easeClosed = useCallback((list: HTMLElement, id: string) => {
    const content = list.firstElementChild;
    const spacer = spacerRef.current;
    if (!(content instanceof HTMLElement) || !spacer) return;
    const start = performance.now();
    let top = list.scrollTop;
    const ease = (now: number) => {
      frameRef.current = null;
      const row = findRunStepRow(list, id);
      const contentHeight = content.offsetHeight;
      // Keep the current position valid while the fold shrinks the content.
      spacer.style.height = `${Math.max(0, top + list.clientHeight - contentHeight)}px`;
      const naturalEnd = Math.max(0, contentHeight - list.clientHeight);
      const above = row
        ? list.getBoundingClientRect().top - row.getBoundingClientRect().top
        : 0;
      const target = Math.max(
        0,
        Math.min(above > 0 ? top - above : top, naturalEnd)
      );
      const remaining = top - target;
      const settled = remaining <= 0.5 && now - start > FOLD_OPEN_MS;
      if (settled || now - start > EASE_MAX_MS) {
        spacer.style.height = "0px";
        return;
      }
      if (remaining > 0.5)
        top -= Math.min(remaining, Math.max(1, remaining * CLOSE_EASE_SHARE));
      list.scrollTop = top;
      lastTopRef.current = list.scrollTop;
      frameRef.current = requestAnimationFrame(ease);
    };
    frameRef.current = requestAnimationFrame(ease);
  }, []);

  // Opening a step stops the follow until the user scrolls back to the end.
  // Closing one at the end follows again: no scroll happens to say so.
  const reveal = useCallback(
    (id: string, open: boolean) => {
      cancelPending();
      if (!open) {
        revealIdRef.current = null;
        if (list && distanceFromEnd(list) <= 1) atEndRef.current = true;
        if (list && !prefersReducedMotion()) easeClosed(list, id);
        return;
      }
      revealIdRef.current = id;
      atEndRef.current = false;
      if (!list) return;
      if (prefersReducedMotion()) {
        // One move, once the fold has opened at once.
        timerRef.current = setTimeout(() => {
          timerRef.current = null;
          const row = findRunStepRow(list, id);
          const delta = row ? revealDelta(list, row) : 0;
          if (delta > 0) {
            list.scrollTop += delta;
            lastTopRef.current = list.scrollTop;
          }
        }, 0);
        return;
      }
      const start = performance.now();
      const easeIntoView = (now: number) => {
        frameRef.current = null;
        // A scroll up, or another step, stops the ease.
        if (revealIdRef.current !== id) return;
        const row = findRunStepRow(list, id);
        if (!row || now - start > EASE_MAX_MS) return;
        const delta = revealDelta(list, row);
        if (delta > 0.5) {
          // At least a pixel, so the browser's rounding does not stall it.
          list.scrollTop += Math.min(delta, Math.max(1, delta * EASE_SHARE));
          lastTopRef.current = list.scrollTop;
        } else if (now - start > FOLD_OPEN_MS) {
          // In view, and the fold has opened.
          return;
        }
        frameRef.current = requestAnimationFrame(easeIntoView);
      };
      frameRef.current = requestAnimationFrame(easeIntoView);
    },
    [list, cancelPending, easeClosed]
  );

  return { listRef: setList, spacerRef, onScroll, reveal };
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
  // A card that arrives while its run works rises in; a saved run's card
  // appears at once.
  const [arrivedLive] = useState(appear && isRunning);
  // Steps already there when the card mounts show at once; later ones rise
  // in.
  const [initialStepIds] = useState(
    () => new Set(steps.map((step) => step.id))
  );
  const { listRef, spacerRef, onScroll, reveal } = useStepListScroll(isRunning);
  const { rowRef, onToggle } = useRevealOnOpen();
  // Kept here, so each step's open state survives a fold of the card.
  const ownOpenState = useRunStepOpenState();
  const { openIds, setOpen } = sharedOpenState ?? ownOpenState;
  const stepOpenState = useMemo<RunStepOpenState>(
    () => ({
      openIds,
      contained: true,
      setOpen: (id, open) => {
        // The list keeps an opened step in view, and the chat the card.
        reveal(id, open);
        onToggle(open);
        setOpen(id, open);
      },
    }),
    [openIds, setOpen, reveal, onToggle]
  );
  // A card that mounts with an open step (a handover) keeps the latest one
  // in view.
  const [initialOpenId] = useState(() => Array.from(openIds).at(-1));
  useEffect(() => {
    if (initialOpenId !== undefined) reveal(initialOpenId, true);
  }, [initialOpenId, reveal]);
  // A card the user folded or opened keeps their choice.
  const userToggled = useRef(startOpen);
  const toggle = () => {
    userToggled.current = true;
    onToggle(!isOpen);
    setIsOpen(!isOpen);
  };

  // Fold closed once text follows; fire once so a manual re-open sticks.
  const didAutoCollapse = useRef(false);
  useEffect(() => {
    if (autoCollapse && !didAutoCollapse.current) {
      didAutoCollapse.current = true;
      if (!userToggled.current) setIsOpen(false);
    }
  }, [autoCollapse]);

  // Open when the run becomes active again: a run that mounted settled, or a
  // waiting card that folded under text and is reused by the first call.
  // Only on that change, so a later fold sticks.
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
  // A card that mounted settled starts its timer when its run starts here.
  useEffect(() => {
    if (isRunning && startedAt === undefined) {
      setStartedAt(streamingStartTime ?? Date.now());
    }
  }, [isRunning, startedAt, streamingStartTime]);
  const elapsedSeconds = useStreamingDuration(isRunning, startedAt);
  const finishedSeconds =
    startedAt !== undefined ? Math.max(1, elapsedSeconds) : durationSeconds;

  // A run that stopped working with no steps (e.g. a wait for the user that
  // ended) has nothing to show. It leaves through Presence's exit, so it
  // fades out and its height closes, instead of vanishing.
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
          // Filled while open; otherwise only on hover, as a step card is.
          filled={isOpen}
          onClick={foldable ? toggle : undefined}
          // The header's own fold button, in every state, so its step count
          // animates as it changes and it lights up with the header.
          rightChildren={
            foldable && (
              <>
                {/* A saved memory's tag, on the right so it never swaps the
                    summary. Shown on a finished card while it is folded. */}
                {!!summary?.memoryChanges?.length && (
                  <Presence show={!isRunning && !isOpen} from="end" width="fit">
                    <MemoryTagWithTooltip changes={summary.memoryChanges} />
                  </Presence>
                )}
                {/* The timer is plain text beside the button: a button label
                    animates its changes, so each tick would flash. A finished
                    run whose title says what it did keeps its time here. */}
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
                {/* The step count is text before the chevron, so the card's
                    chevron lines up with its steps' chevrons. */}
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
            // The steps, 0.25rem apart. A step card
            // inside has no padding of its own, so its title lines up with
            // the card's own title.
            <div
              ref={listRef}
              onScroll={onScroll}
              className={cn(RUN_STEP_LIST_MAX_HEIGHT_CLASS, "overflow-y-auto")}
            >
              <RunStepOpenContext.Provider value={stepOpenState}>
                <Section alignItems="stretch" gap={1} height="auto">
                  {steps.map((step, index) => (
                    // A step that streams in rises in, after the card opens
                    // room for it. Steps already there when the card mounts
                    // (a saved run) appear at once.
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
              {/* Holds the list's scroll while a step closes (`easeClosed`). */}
              <div ref={spacerRef} aria-hidden />
            </div>
          }
          // The card's own title, the same header a hoisted run card has.
          // It swaps when the run's state changes (working, done);
          // while working, a new activity updates the text in place, so the
          // shimmer never restarts.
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
